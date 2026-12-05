import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from serenitydevserver import (
    StreamingThoughtFilter,
    extract_json,
    extract_thought_and_visible,
    format_chat_prompt,
    get_stop_tokens,
    strip_thought_blocks,
)


class TestThoughtAndToolParsing(unittest.TestCase):
    def test_prefilled_gemma4_thought_stripped_no_false_tool_call(self):
        raw = (
            'I should check the workspace using list_directory(".") first, '
            'or maybe read_file("serenitydevserver.py").\n'
            '<channel|>\n'
            'Here is the summary of the repository.'
        )
        thoughts, visible = extract_thought_and_visible(raw)
        self.assertIn('list_directory(".")', thoughts)
        self.assertEqual(visible, "Here is the summary of the repository.")
        self.assertIsNone(extract_json(raw))

    def test_prefilled_qwen3_think_stripped_no_false_tool_call(self):
        raw = (
            'Let me think about calling list_directory(".") or run_command("dir").\n'
            '</think>\n'
            'The project uses FastAPI.'
        )
        thoughts, visible = extract_thought_and_visible(raw)
        self.assertIn('run_command("dir")', thoughts)
        self.assertEqual(visible, "The project uses FastAPI.")
        self.assertIsNone(extract_json(raw))

    def test_prose_mention_does_not_trigger_tool_call(self):
        prose = 'You can inspect files by calling list_directory(".") in Python.'
        self.assertIsNone(extract_json(prose))

    def test_package_json_with_name_key_ignored(self):
        pkg = '```json\n{"name": "SerenityDev", "version": "1.6.0", "main": "./dist/extension.js"}\n```'
        self.assertIsNone(extract_json(pkg))

    def test_valid_ptc_and_native_and_external_tools(self):
        ptc = '```python\nlist_directory(path="./src", depth=2)\n```'
        res_ptc = extract_json(ptc)
        self.assertIsNotNone(res_ptc)
        self.assertEqual(res_ptc["target"], "list_directory")
        self.assertEqual(res_ptc["arguments_or_instructions"]["depth"], 2)

        native = '<|tool_call>call:read_file{path: "README.md"}<tool_call|>'
        res_nat = extract_json(native)
        self.assertIsNotNone(res_nat)
        self.assertEqual(res_nat["target"], "read_file")
        self.assertEqual(res_nat["arguments_or_instructions"]["path"], "README.md")

        ext = '```json\n{"name": "vscode_find_files", "arguments": {"pattern": "*.py"}}\n```'
        self.assertIsNone(extract_json(ext))
        res_ext = extract_json(ext, extra_tools={"vscode_find_files"})
        self.assertIsNotNone(res_ext)
        self.assertEqual(res_ext["target"], "vscode_find_files")

    def test_streaming_thought_filter_isolation_across_llm_families(self):
        models_cases = [
            ("gemma-4-26B-A4B-it-qat-UD-Q4_K_XL", True, ["secret thought", "<channel|>", "Visible answer."]),
            ("gemma-4-E4B-it-Coder.Q4_K_M", True, ["internal ", "plan", "<channel|>", "E4B answer."]),
            ("Qwen3.8-27B-UD-Q4_K_XL", True, ["reasoning ", "step", "</think>", "Final Qwen3 answer."]),
            ("Olmo-3-7B-Think-UD-Q4_K_XL", True, ["olmo ", "think", "</think>", "Olmo answer."]),
            ("Phi-4-mini-reasoning-UD-Q4_K_XL", True, ["phi ", "trace", "</think>", "Phi answer."]),
            ("codegemma-7b-it-f16", False, ["CodeGemma ", "answer."]),
            ("gemma-3.1-420M-GHZdoctored-genshin.Q8_0", False, ["Gemma3 ", "answer."]),
            ("NVIDIA-Nemotron-3.5-Lightning-30B-A3B-IQ4_XS", False, ["Nemotron ", "answer."]),
            ("LFM3-1.7B-Q8_0", False, ["LFM3 ", "answer."]),
            ("granite-4.2-3b-Q6_K", False, ["Granite ", "answer."]),
            ("Llama-3.1-8B-Instruct", False, ["Llama3 ", "answer."]),
        ]
        msgs = [{"role": "system", "content": "Sys"}, {"role": "user", "content": "Hi"}]
        for model_name, expect_thought_start, chunks in models_cases:
            prompt, starts_in_thought = format_chat_prompt(model_name, msgs, enable_thinking=True)
            self.assertEqual(starts_in_thought, expect_thought_start, f"Mismatch for {model_name}")
            stops = get_stop_tokens(model_name)
            self.assertTrue(len(stops) >= 2)
            self.assertTrue(len(prompt) > 10)

            tf = StreamingThoughtFilter(start_in_thought=starts_in_thought)
            thoughts_out = []
            content_out = []
            for ch in chunks:
                for ev in tf.feed(ch):
                    if ev["type"] == "thought":
                        thoughts_out.append(ev["content"])
                    elif ev["type"] == "content":
                        content_out.append(ev["content"])
            for ev in tf.flush():
                if ev["type"] == "thought":
                    thoughts_out.append(ev["content"])
                elif ev["type"] == "content":
                    content_out.append(ev["content"])

            joined_content = "".join(content_out)
            joined_thoughts = "".join(thoughts_out)
            if expect_thought_start:
                self.assertNotIn("secret thought", joined_content)
                self.assertNotIn("reasoning", joined_content)
                self.assertTrue(len(joined_thoughts) > 0)
            self.assertIn("answer.", joined_content)

    def test_truncated_unclosed_thought_never_leaks_to_content(self):
        tf = StreamingThoughtFilter(start_in_thought=True)
        events = []
        for ch in ["partial internal ", "reasoning without close"]:
            events.extend(tf.feed(ch))
        events.extend(tf.flush())
        content_events = [e for e in events if e.get("type") == "content"]
        self.assertEqual(content_events, [])
        self.assertEqual(tf.flush_remaining(), "")


if __name__ == "__main__":
    unittest.main()
