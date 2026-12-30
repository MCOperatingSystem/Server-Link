// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.Logout
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.BatteryChargingFull
import androidx.compose.material.icons.rounded.Call
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.Folder
import androidx.compose.material.icons.rounded.Forum
import androidx.compose.material.icons.rounded.Hub
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material.icons.rounded.Notifications
import androidx.compose.material.icons.rounded.PhoneAndroid
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.ListItem
import androidx.compose.material3.ListItemDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr

@Composable
fun SettingsTab() {
    val app = App.app
    val context = LocalContext.current
    val node = liveNode()
    val admin = node.isAdmin()
    val plan = node.plan()
    val myName = plan["members"].asMap()[node.device].asMap()["name"].asStr(node.name)
    var renameMe by remember { mutableStateOf(false) }
    var renameNet by remember { mutableStateOf(false) }
    var leaving by remember { mutableStateOf(false) }
    val pm = context.getSystemService(PowerManager::class.java)
    val background = pm?.isIgnoringBatteryOptimizations(context.packageName) ?: true
    val notify = Build.VERSION.SDK_INT < 33 ||
        context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
    val version = try { context.packageManager.getPackageInfo(context.packageName, 0).versionName } catch (e: Exception) { "?" }

    val c = MaterialTheme.colorScheme
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        ScreenHeader("Settings")
        Column(Modifier.padding(horizontal = 16.dp)) {
            SectionTitle("This phone")
            Group {
                Item("Name", myName + if (admin) "" else " · the admin can change it", icon = Icons.Rounded.PhoneAndroid, tint = c.secondary,
                    onClick = if (admin) ({ renameMe = true }) else null) {
                    if (admin) Icon(Icons.Rounded.Edit, contentDescription = "Change", tint = c.onSurfaceVariant)
                }
                Item("Messages when the app is closed", if (background) "On" else "Off: only while the app is open",
                    icon = Icons.Rounded.BatteryChargingFull, tint = c.primary) {
                    Switch(checked = background, onCheckedChange = {
                        try {
                            context.startActivity(if (!background) Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                Uri.parse("package:${context.packageName}")) else Intent(android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                        } catch (e: Exception) {
                        }
                    })
                }
                Item("Notifications", if (notify) "On" else "Off: you won't see new messages", icon = Icons.Rounded.Notifications,
                    tint = c.tertiary, onClick = if (notify) null else ({
                        context.startActivity(Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE, context.packageName))
                    })) {
                    if (notify) Icon(Icons.Rounded.CheckCircle, contentDescription = null, tint = c.primary)
                    else TextButton(onClick = {
                        context.startActivity(Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE, context.packageName))
                    }) { Text("Turn on") }
                }
                val rings = node.settings()["calls"] != false
                Item("Ring for calls", if (rings) "Also in Do Not Disturb and on silent" else "Off: nobody can call this phone in Server Link",
                    icon = Icons.Rounded.Call, tint = c.secondary) {
                    Switch(checked = rings, onCheckedChange = { on -> node.saveSettings(node.settings().also { it["calls"] = on }); app.changed() })
                }
                Item("Received files", "Downloads/Server Link", icon = Icons.Rounded.Folder, tint = Color(0xFFF0A23B))
            }

            SectionTitle("This network")
            Group {
                Item(plan["network"].asMap()["name"].asStr("Your network"),
                    if (node.isCreator()) "You made it" else if (admin) "You're an admin" else "You're a member",
                    icon = Icons.Rounded.Hub, tint = c.primary, onClick = if (admin) ({ renameNet = true }) else null) {
                    if (admin) Icon(Icons.Rounded.Edit, contentDescription = "Rename", tint = c.onSurfaceVariant)
                }
                if (admin) Item("Messenger for everyone", icon = Icons.Rounded.Forum, tint = c.secondary) {
                    Switch(checked = node.messengerOn(), onCheckedChange = { work({ node.setMessenger(it) }) })
                }
                Item(if (node.isCreator()) "Delete the network" else "Leave the network", icon = Icons.AutoMirrored.Rounded.Logout,
                    tint = c.error, titleColor = c.error, onClick = { leaving = true })
            }

            SectionTitle("Networks on this phone")
            Group {
                for (slot in app.slots()) {
                    val joined = app.nodeOf(slot).network() != null
                    Item(app.networkName(slot), if (joined) null else "Not joined yet", lead = { Avatar(app.networkName(slot), 42) },
                        onClick = { app.switchTo(slot) }) {
                        if (slot == app.current) Icon(Icons.Rounded.CheckCircle, contentDescription = "Shown now", tint = c.primary)
                    }
                }
                Item("Join or make another network", icon = Icons.Rounded.Add, tint = c.primary, onClick = { app.addNetwork() })
            }

            SectionTitle("About")
            Group {
                Item("Server Link $version", "End-to-end encrypted (AES-256), also at home", icon = Icons.Rounded.Lock, tint = c.primary)
            }
            Spacer(Modifier.height(24.dp))
        }
    }
    if (renameMe) AskText("This phone's name", myName, "Name") { n ->
        renameMe = false
        if (n != null) { node.name = n; work({ node.renameMember(node.device, n) }) }
    }
    if (renameNet) AskText("Network name", plan["network"].asMap()["name"].asStr(), "Name") { n ->
        renameNet = false
        if (n != null) work({ node.renameNetwork(n) })
    }
    if (leaving) Confirm(if (node.isCreator()) "Delete the network? Every machine leaves it, and its channels are gone. This can't be undone."
        else "Leave the network? To come back you need its code again.", if (node.isCreator()) "Delete" else "Leave") { yes ->
        leaving = false
        if (yes) {
            val slot = app.current
            val creator = node.isCreator()
            app.background({ if (creator) node.deleteNetwork() else node.leave() }) { error ->
                if (error != null) android.widget.Toast.makeText(context, error, android.widget.Toast.LENGTH_LONG).show()
                else app.forget(slot)
                LinkService.restart(context)
                app.changed()
            }
        }
    }
}
