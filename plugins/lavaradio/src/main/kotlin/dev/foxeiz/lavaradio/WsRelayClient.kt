package dev.foxeiz.lavaradio

import org.slf4j.LoggerFactory
import org.springframework.beans.factory.DisposableBean
import org.springframework.stereotype.Service
import java.net.URI
import java.net.http.HttpClient
import java.net.http.WebSocket
import java.nio.ByteBuffer
import java.time.Duration
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.CompletionStage
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

interface RelaySink {
    fun sendOpus(guildId: Long, opusBytes: ByteArray)

    fun sendReset(guildId: Long)
}

@Service
class WsRelayClient(
    private val config: RadioConfig,
) : RelaySink, DisposableBean {
    private val log = LoggerFactory.getLogger(WsRelayClient::class.java)
    private val queue = ArrayBlockingQueue<ByteArray>(QUEUE_CAPACITY)
    private val running = AtomicBoolean(true)
    private val socketRef = AtomicReference<WebSocket?>(null)
    private val httpClient = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(CONNECT_TIMEOUT_SECONDS))
        .build()

    private val workerThread = Thread(::runWorker, "lavaradio-ws-relay").apply {
        isDaemon = true
        start()
    }

    override fun sendOpus(guildId: Long, opusBytes: ByteArray) {
        enqueue(PacketCodec.encodeOpusPacket(guildId, opusBytes))
    }

    override fun sendReset(guildId: Long) {
        val resetFrame = PacketCodec.encodeReset(guildId)
        if (!queue.offer(resetFrame)) {
            // drop the oldest buffered audio frame so reset control frames stay timely
            queue.poll()
            queue.offer(resetFrame)
        }
    }

    override fun destroy() {
        if (!running.compareAndSet(true, false)) {
            return
        }
        workerThread.interrupt()
        closeActiveSocket()
    }

    private fun enqueue(frame: ByteArray) {
        if (!running.get()) {
            return
        }
        if (!queue.offer(frame)) {
            queue.poll()
            queue.offer(frame)
        }
    }

    private fun runWorker() {
        var backoffMs = INITIAL_BACKOFF_MS
        while (running.get()) {
            try {
                val nextFrame = queue.poll(IDLE_POLL_MS, TimeUnit.MILLISECONDS) ?: continue
                val socket = ensureConnected()
                if (socket == null) {
                    Thread.sleep(backoffMs)
                    backoffMs = minOf(backoffMs * 2, MAX_BACKOFF_MS)
                    continue
                }
                backoffMs = INITIAL_BACKOFF_MS
                socket.sendBinary(ByteBuffer.wrap(nextFrame), true).join()
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
                break
            } catch (ex: Exception) {
                log.debug("lavaradio websocket send failed, resetting connection: {}", ex.message)
                closeActiveSocket()
            }
        }
        closeActiveSocket()
    }

    private fun ensureConnected(): WebSocket? {
        socketRef.get()?.let { existing ->
            if (!existing.isOutputClosed) {
                return existing
            }
        }
        val path = config.wsPath.let { if (it.startsWith('/')) it else "/$it" }
        val uri = URI.create("ws://${config.resolvedWsHost()}:${config.resolvedWsPort()}$path")
        val builder = httpClient.newWebSocketBuilder()
            .connectTimeout(Duration.ofSeconds(CONNECT_TIMEOUT_SECONDS))
        val secret = config.resolvedSecret()
        if (secret.isNotEmpty()) {
            builder.header(SECRET_HEADER, secret)
        }
        return runCatching {
            val connected = builder.buildAsync(uri, SocketListener(socketRef)).join()
            socketRef.set(connected)
            log.info("Connected lavaradio relay to {}", uri)
            connected
        }.onFailure { ex ->
            log.debug("Failed to connect lavaradio relay to {}: {}", uri, ex.message)
        }.getOrNull()
    }

    private fun closeActiveSocket() {
        val existing = socketRef.getAndSet(null) ?: return
        runCatching {
            existing.sendClose(WebSocket.NORMAL_CLOSURE, "shutdown").join()
        }
    }

    private class SocketListener(
        private val socketRef: AtomicReference<WebSocket?>,
    ) : WebSocket.Listener {
        override fun onClose(webSocket: WebSocket, statusCode: Int, reason: String?): CompletionStage<*>? {
            socketRef.compareAndSet(webSocket, null)
            return super.onClose(webSocket, statusCode, reason)
        }

        override fun onError(webSocket: WebSocket, error: Throwable) {
            socketRef.compareAndSet(webSocket, null)
            super.onError(webSocket, error)
        }
    }

    companion object {
        const val SECRET_HEADER = "X-LavaRadio-Secret"
        private const val QUEUE_CAPACITY = 512
        private const val IDLE_POLL_MS = 250L
        private const val CONNECT_TIMEOUT_SECONDS = 3L
        private const val INITIAL_BACKOFF_MS = 500L
        private const val MAX_BACKOFF_MS = 5000L
    }
}
