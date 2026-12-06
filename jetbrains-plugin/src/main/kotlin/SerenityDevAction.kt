package com.serenitydev

import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.actionSystem.CommonDataKeys
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.command.WriteCommandAction
import com.intellij.openapi.ui.Messages
import com.google.gson.JsonParser
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException

class SerenityDevAction : AnAction() {
    private val client = OkHttpClient()
    private val sessionId = java.util.UUID.randomUUID().toString()
    private val baseUrl = "http://localhost:8002"

    @Volatile
    private var registeredFp: String? = null

    private fun registerClient(identity: PqcAuthV2.IdentityPrivateV2, apiKey: String): Boolean {
        val pub = identity.publicIdentity
        val fp = pub.fpV2()
        val regJson = """{"fp_v2":"$fp","identity_public_v2":"${PqcAuthV2.b64uEncode(pub.toBytes())}","kem_x25519_pk":"${PqcAuthV2.b64uEncode(pub.kemX25519Pk)}","kem_mlkem768_pk":"${PqcAuthV2.b64uEncode(pub.kemMlkem768Pk)}","sig_ed25519_pk":"${PqcAuthV2.b64uEncode(pub.sigEd25519Pk)}","sig_mldsa65_pk":"${PqcAuthV2.b64uEncode(pub.sigMldsa65Pk)}","client":"jetbrains-plugin"}"""
        val regBytes = regJson.toByteArray(Charsets.UTF_8)
        val regBody = regBytes.toRequestBody("application/json".toMediaType())
        val sigHeaders = PqcAuthV2.signHttpRequestV2(identity, "POST", "/api/pqc/register-client", regBytes)

        val reqBuilder = Request.Builder()
            .url("$baseUrl/api/pqc/register-client")
            .post(regBody)
        for ((k, v) in sigHeaders) {
            reqBuilder.header(k, v)
        }
        if (apiKey.isNotBlank()) {
            reqBuilder.header("X-API-Key", apiKey)
            reqBuilder.header("Authorization", "Bearer $apiKey")
        }

        return client.newCall(reqBuilder.build()).execute().use { resp ->
            if (resp.isSuccessful) {
                registeredFp = fp
                true
            } else {
                false
            }
        }
    }

    private fun buildAskRequest(
        identity: PqcAuthV2.IdentityPrivateV2,
        payloadBytes: ByteArray,
        apiKey: String
    ): Request {
        val body = payloadBytes.toRequestBody("application/json".toMediaType())
        val sigHeaders = PqcAuthV2.signHttpRequestV2(identity, "POST", "/ask", payloadBytes)
        val requestBuilder = Request.Builder()
            .url("$baseUrl/ask")
            .post(body)
        for ((k, v) in sigHeaders) {
            requestBuilder.header(k, v)
        }
        if (apiKey.isNotBlank()) {
            requestBuilder.header("X-API-Key", apiKey)
            requestBuilder.header("Authorization", "Bearer $apiKey")
        }
        return requestBuilder.build()
    }

    private fun escapeJsonString(str: String): String {
        val builder = StringBuilder()
        for (ch in str) {
            when (ch) {
                '\"' -> builder.append("\\\"")
                '\\' -> builder.append("\\\\")
                '\n' -> builder.append("\\n")
                '\r' -> builder.append("\\r")
                '\t' -> builder.append("\\t")
                else -> {
                    if (ch.code < 32) {
                        builder.append(String.format("\\u%04x", ch.code))
                    } else {
                        builder.append(ch)
                    }
                }
            }
        }
        return builder.toString()
    }

    override fun actionPerformed(e: AnActionEvent) {
        val project = e.project ?: return
        val editor = e.getData(CommonDataKeys.EDITOR) ?: return

        // 1. Prompt user for instruction in Android Studio / IntelliJ UI
        val userPrompt = Messages.showInputDialog(
            project,
            "Enter instruction for SerenityDev:",
            "SerenityDev Assistant",
            Messages.getQuestionIcon(),
            "Refactor this code for safety and readability",
            null
        ) ?: return

        if (userPrompt.isBlank()) return

        // 2. Obtain editor selection boundaries and context text
        val selectionModel = editor.selectionModel
        val hasSelection = selectionModel.hasSelection()
        val startOffset = if (hasSelection) selectionModel.selectionStart else 0
        val endOffset = if (hasSelection) selectionModel.selectionEnd else editor.document.textLength
        val contextText = if (hasSelection) selectionModel.selectedText ?: "" else editor.document.text
        val document = editor.document

        // 3. Dispatch async POST request to local devserver
        Thread {
            try {
                val escapedPrompt = escapeJsonString(userPrompt)
                val escapedContext = escapeJsonString(contextText)

                val jsonPayload = """{"prompt": "$escapedPrompt", "context": "$escapedContext", "session_id": "$sessionId"}"""
                val payloadBytes = jsonPayload.toByteArray(Charsets.UTF_8)
                val apiKey = System.getenv("LOCAL_API_KEY") ?: System.getenv("SERENITY_API_KEY") ?: ""

                val identity = PqcAuthV2.loadOrCreateIdentity()
                val fp = identity.publicIdentity.fpV2()
                if (registeredFp != fp) {
                    try {
                        registerClient(identity, apiKey)
                    } catch (_: IOException) {
                        // Proceed to /ask; if server requires registration it will return 401 and trigger retry
                    }
                }

                var response = client.newCall(buildAskRequest(identity, payloadBytes, apiKey)).execute()
                if (response.code == 401) {
                    val registered = try {
                        registerClient(identity, apiKey)
                    } catch (_: IOException) {
                        false
                    }
                    if (registered) {
                        response.close()
                        response = client.newCall(buildAskRequest(identity, payloadBytes, apiKey)).execute()
                    }
                }

                response.use { res ->
                    val responseBody = res.body?.string() ?: "{}"

                    // Parse answer field from JSON response via Gson bundled in IntelliJ SDK
                    var answer = try {
                        val jsonObj = JsonParser.parseString(responseBody).asJsonObject
                        jsonObj.get("answer")?.asString ?: "No response returned."
                    } catch (pe: Exception) {
                        responseBody
                    }

                    // Clean up generic model header fallback if answer is empty
                    if (answer.startsWith("Generated by ") && answer.lines().size <= 2) {
                        answer = "SerenityDev executed request without text output."
                    }

                    // 4. Perform Thread-Safe Editor Replacement & UI Dialog update on EDT
                    ApplicationManager.getApplication().invokeLater {
                        if (hasSelection && answer.isNotBlank()) {
                            WriteCommandAction.runWriteCommandAction(project) {
                                document.replaceString(startOffset, endOffset, answer)
                            }
                            Messages.showInfoMessage(project, "Code successfully refactored by SerenityDev.", "SerenityDev Success")
                        } else {
                            Messages.showInfoMessage(project, answer, "SerenityDev Output")
                        }
                    }
                }
            } catch (ex: IOException) {
                // Display user-facing error dialog on EDT
                ApplicationManager.getApplication().invokeLater {
                    Messages.showErrorDialog(
                        project,
                        "SerenityDev Error: Orchestrator not reachable on port 8002.\nDetail: ${ex.message}",
                        "SerenityDev Offline"
                    )
                }
            }
        }.start()
    }
}
