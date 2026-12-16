package dev.foxeiz.lavaradio

import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter
import org.slf4j.LoggerFactory

class AudioTapFilter(
    private val guildId: Long,
    private val output: FloatPcmAudioFilter,
    private val encoder: OpusFrameEncoder,
    private val relaySink: RelaySink,
    private val onClose: () -> Unit = {},
) : FloatPcmAudioFilter {
    private val log = LoggerFactory.getLogger(AudioTapFilter::class.java)

    override fun process(input: Array<FloatArray>, offset: Int, length: Int) {
        // tap before downstream filters may mutate pcm buffers in place
        runCatching {
            encoder.pushFloatPcm(input, offset, length)
        }.onFailure { ex ->
            log.warn("lavaradio tap failed for guild {}: {}", guildId, ex.message)
        }
        output.process(input, offset, length)
    }

    override fun seekPerformed(requestedTime: Long, providedTime: Long) {
        runCatching {
            encoder.reset()
            relaySink.sendReset(guildId)
        }.onFailure { ex ->
            log.debug("lavaradio reset on seek failed for guild {}: {}", guildId, ex.message)
        }
        output.seekPerformed(requestedTime, providedTime)
    }

    override fun flush() {
        runCatching {
            encoder.reset()
        }.onFailure { ex ->
            log.debug("lavaradio flush failed for guild {}: {}", guildId, ex.message)
        }
        output.flush()
    }

    override fun close() {
        runCatching {
            onClose()
            encoder.close()
            relaySink.sendReset(guildId)
        }.onFailure { ex ->
            log.debug("lavaradio close failed for guild {}: {}", guildId, ex.message)
        }
        output.close()
    }
}
