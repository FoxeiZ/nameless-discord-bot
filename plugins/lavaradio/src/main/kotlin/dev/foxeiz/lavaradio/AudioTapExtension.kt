package dev.foxeiz.lavaradio

import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter
import com.sedmelluq.discord.lavaplayer.format.AudioDataFormat
import dev.arbjerg.lavalink.api.AudioFilterExtension
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import org.slf4j.LoggerFactory
import org.springframework.stereotype.Service

@Service
class AudioTapExtension(
    private val config: RadioConfig,
    private val relaySink: RelaySink,
    private val tapTracker: TapStateTracker,
) : AudioFilterExtension {
    private val log = LoggerFactory.getLogger(AudioTapExtension::class.java)

    override val name: String = "lavaradio"

    override fun isEnabled(data: JsonElement): Boolean {
        val (guildId, enabled) = parseFilterGuild(data)
        if (guildId != null) {
            tapTracker.setFilterConfigured(guildId, config.enabled && enabled)
        }
        return config.enabled && guildId != null && enabled
    }

    override fun build(
        data: JsonElement,
        format: AudioDataFormat?,
        output: FloatPcmAudioFilter?,
    ): FloatPcmAudioFilter? {
        if (output == null || !config.enabled) {
            return output
        }

        val guildId = parseEnabledGuildId(data) ?: return output
        if (format == null || format.sampleRate != OpusFrameEncoder.SAMPLE_RATE) {
            log.warn(
                "Unsupported audio format for lavaradio on guild {}: sampleRate={}",
                guildId,
                format?.sampleRate,
            )
            return output
        }

        return runCatching {
            val opusCodec = LavaplayerOpusCodec(config.resolvedOpusQuality())
            val encoder = OpusFrameEncoder(format.channelCount, opusCodec) { opusBytes ->
                relaySink.sendOpus(guildId, opusBytes)
            }
            val handle = tapTracker.registerTap(guildId)
            AudioTapFilter(guildId, output, encoder, relaySink) { handle.close() }
        }.onFailure { ex ->
            log.warn("Failed to initialize lavaradio filter for guild {}: {}", guildId, ex.message)
        }.getOrDefault(output)
    }

    companion object {
        fun parseFilterGuild(data: JsonElement): Pair<Long?, Boolean> {
            val obj = data as? JsonObject ?: return null to false
            val enabled = obj["enabled"]?.jsonPrimitive?.booleanOrNull ?: false
            val rawGuildId = obj["guildId"]?.jsonPrimitive?.contentOrNull ?: return null to enabled
            val parsed = rawGuildId.toLongOrNull()?.takeIf { it > 0L }
            return parsed to enabled
        }

        fun parseEnabledGuildId(data: JsonElement): Long? {
            val (guildId, enabled) = parseFilterGuild(data)
            return if (enabled) guildId else null
        }
    }
}
