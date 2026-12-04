package com.kraveil.connect.core

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** One-way requests from outside the UI (a notification tap) to the shell. A counter, so asking twice still fires. */
object ShellNavigation {
    private val _showKraveil = MutableStateFlow(0)
    val showKraveil: StateFlow<Int> = _showKraveil.asStateFlow()

    fun requestKraveilTab() {
        _showKraveil.value += 1
    }
}
