package com.apptvclient.audio

import android.media.audiofx.AudioEffect
import android.media.audiofx.DynamicsProcessing
import android.media.audiofx.LoudnessEnhancer
import android.os.Build
import android.util.Log
import androidx.annotation.RequiresApi
import androidx.media3.common.C
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import com.brentvatne.exoplayer.RNVExoplayerPlugin
import java.util.concurrent.ConcurrentHashMap

/**
 * Real-time loudness leveling + dialogue emphasis for every video player created
 * by react-native-video (library playback and the continuous live-TV schedule).
 * The media files are never modified.
 *
 * Chain (API 28+, DynamicsProcessing):
 *  1. Pre-EQ   – trims sub-bass/boom and lifts the 1–4 kHz speech-presence region,
 *                so voices stand out over soundtrack and effects.
 *  2. MBC      – three-band compressor acting as an automatic gain control:
 *                low thresholds + high ratios + make-up gain pull quiet videos up
 *                and loud videos down to the same level while they play. The
 *                bass and treble bands get less make-up gain than the voice band,
 *                so when music/explosions kick in they are squashed harder than
 *                dialogue and the overall loudness stays constant.
 *                A gentle expander keeps background hiss from being amplified
 *                during silences.
 *  3. Limiter  – brick-wall safety so the extra gain never clips.
 */
class AudioNormalizationPlugin : RNVExoplayerPlugin {
  private data class PlayerEffects(
    val player: ExoPlayer,
    val listener: Player.Listener,
    var sessionId: Int = C.AUDIO_SESSION_ID_UNSET,
    var effect: AudioEffect? = null,
  )

  private val effects = ConcurrentHashMap<String, PlayerEffects>()

  override fun onInstanceCreated(id: String, player: ExoPlayer) {
    val listener = object : Player.Listener {
      override fun onAudioSessionIdChanged(audioSessionId: Int) {
        attachToSession(id, audioSessionId)
      }
    }

    effects[id] = PlayerEffects(player, listener)
    player.addListener(listener)

    if (player.audioSessionId != C.AUDIO_SESSION_ID_UNSET) {
      attachToSession(id, player.audioSessionId)
    }
  }

  override fun onInstanceRemoved(id: String, player: ExoPlayer) {
    effects.remove(id)?.let { state ->
      state.player.removeListener(state.listener)
      releaseEffect(state)
    }
  }

  private fun attachToSession(id: String, sessionId: Int) {
    if (sessionId == C.AUDIO_SESSION_ID_UNSET) return
    val state = effects[id] ?: return
    if (state.sessionId == sessionId && state.effect != null) return

    releaseEffect(state)
    state.sessionId = sessionId

    state.effect = try {
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
        createDynamicsProcessor(sessionId)
      } else {
        createLegacyEnhancer(sessionId)
      }
    } catch (error: RuntimeException) {
      Log.w(TAG, "Audio normalization is unavailable for session $sessionId", error)
      null
    }
  }

  private fun releaseEffect(state: PlayerEffects) {
    try {
      state.effect?.enabled = false
      state.effect?.release()
    } catch (error: RuntimeException) {
      Log.w(TAG, "Could not release audio normalization", error)
    } finally {
      state.effect = null
      state.sessionId = C.AUDIO_SESSION_ID_UNSET
    }
  }

  private fun createLegacyEnhancer(sessionId: Int): AudioEffect =
    LoudnessEnhancer(sessionId).apply {
      // LoudnessEnhancer includes peak protection on Android. This fallback is
      // used on API 24-27, where DynamicsProcessing does not exist yet.
      setTargetGain(LEGACY_GAIN_MILLIBELS)
      enabled = true
    }

  @RequiresApi(Build.VERSION_CODES.P)
  private fun createDynamicsProcessor(sessionId: Int): AudioEffect {
    val preEq = DynamicsProcessing.Eq(true, true, PRE_EQ.size).apply {
      PRE_EQ.forEachIndexed { index, (cutoffHz, gainDb) ->
        setBand(index, DynamicsProcessing.EqBand(true, cutoffHz, gainDb))
      }
    }

    val mbc = DynamicsProcessing.Mbc(true, true, MBC_BANDS.size).apply {
      MBC_BANDS.forEachIndexed { index, band -> setBand(index, band.toMbcBand()) }
    }

    val limiter = DynamicsProcessing.Limiter(
      true, // inUse
      true, // enabled
      0, // linkGroup
      1f, // attackTime ms
      80f, // releaseTime ms
      10f, // ratio
      -2f, // threshold dB
      0f, // postGain dB
    )

    val config = DynamicsProcessing.Config.Builder(
      DynamicsProcessing.VARIANT_FAVOR_TIME_RESOLUTION,
      CHANNEL_COUNT,
      true, // preEqInUse
      PRE_EQ.size,
      true, // mbcInUse
      MBC_BANDS.size,
      false, // postEqInUse
      0,
      true, // limiterInUse
    )
      .setPreEqAllChannelsTo(preEq)
      .setMbcAllChannelsTo(mbc)
      .setLimiterAllChannelsTo(limiter)
      .build()

    return DynamicsProcessing(0, sessionId, config).apply { enabled = true }
  }

  /** One compressor band; frequencies in Hz, times in ms, levels in dB. */
  private data class Band(
    val cutoffHz: Float,
    val attackMs: Float,
    val releaseMs: Float,
    val ratio: Float,
    val thresholdDb: Float,
    val kneeDb: Float,
    val gateDb: Float,
    val expanderRatio: Float,
    val makeupDb: Float,
  ) {
    @RequiresApi(Build.VERSION_CODES.P)
    fun toMbcBand() = DynamicsProcessing.MbcBand(
      true,
      cutoffHz,
      attackMs,
      releaseMs,
      ratio,
      thresholdDb,
      kneeDb,
      gateDb,
      expanderRatio,
      0f,
      makeupDb,
    )
  }

  private companion object {
    const val TAG = "AppTVAudio"
    const val CHANNEL_COUNT = 2
    const val LEGACY_GAIN_MILLIBELS = 600

    /** Upper cutoff (Hz) to gain (dB). Shapes the signal before compression. */
    val PRE_EQ = listOf(
      80f to -5f, // sub-bass rumble / music kick
      200f to -2f, // boom and muddiness
      1_000f to 0f, // voice body
      4_000f to 3.5f, // speech presence / intelligibility
      8_000f to 1f, // consonant clarity
      20_000f to -1f, // hiss and cymbals
    )

    /*
     * Steady-state behaviour of the voice band (threshold -42, ratio 5, +19):
     *   quiet video, dialogue at -40 dB -> ~-23 dB
     *   loud video,  dialogue at -15 dB -> ~-17.6 dB
     * A 25 dB difference between sources becomes ~5 dB.
     * Bass/treble bands get harder ratios and less make-up gain, so loud music
     * and effects end up several dB below dialogue instead of on top of it.
     * Release times of a few hundred ms make the gain follow the content
     * smoothly (no pumping between words) while still reacting within a
     * second when a loud scene or song starts.
     */
    val MBC_BANDS = listOf(
      // Low: bass, music beats, explosions.
      Band(250f, 8f, 350f, 8f, -40f, 8f, -70f, 1.5f, 10f),
      // Mid: dialogue band.
      Band(4_000f, 15f, 450f, 5f, -42f, 10f, -62f, 1.8f, 19f),
      // High: sibilance, cymbals, effects.
      Band(20_000f, 5f, 250f, 6f, -45f, 8f, -70f, 1.5f, 12f),
    )
  }
}
