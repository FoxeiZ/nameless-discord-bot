package dev.foxeiz.lavaradio

import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.stereotype.Component

@Component
@ConfigurationProperties(prefix = "plugins.lavaradio")
class RadioConfig {
    var enabled: Boolean = true
    var wsHost: String = "127.0.0.1"
    var wsPort: Int = 8765
    var wsPath: String = "/lavaradio"
    var wsSecret: String = ""
    var opusQuality: Int = 10

    fun resolvedSecret(): String =
        wsSecret.ifBlank { System.getenv("WEBRADIO_WS_SECRET").orEmpty() }

    fun resolvedWsPort(): Int =
        System.getenv("WEBRADIO_WS_PORT")?.toIntOrNull()?.takeIf { it in 1..65535 } ?: wsPort.coerceIn(1, 65535)

    fun resolvedWsHost(): String =
        System.getenv("WEBRADIO_WS_HOST")?.takeIf { it.isNotBlank() } ?: wsHost

    fun resolvedOpusQuality(): Int =
        opusQuality.coerceIn(0, 10)
}
