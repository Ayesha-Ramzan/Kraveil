package com.kraveil.connect

import android.app.Application
import com.kraveil.connect.chat.ChatHub
import com.kraveil.connect.voice.VoiceHub

class KraveilConnectApplication : Application() {
    override fun onCreate() {
        super.onCreate()
        // Both only store a reference; the keystore and the audio stack are touched when first needed.
        ChatHub.install(this)
        VoiceHub.install(this)
    }
}
