// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** After a restart (or an update) the phone is reachable again by itself. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (App.app.node.network() != null) LinkService.start(context)
    }
}
