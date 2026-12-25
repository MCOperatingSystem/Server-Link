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
import androidx.compose.material.icons.filled.Check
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

@OptIn(ExperimentalMaterial3Api::class)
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
    val clear = ListItemDefaults.colors(containerColor = Color.Transparent)

    Scaffold(contentWindowInsets = WindowInsets(0), topBar = { TopAppBar(title = { Text("Settings") }) }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
            SectionTitle("This phone")
            InfoCard {
                ListItem(colors = clear, headlineContent = { Text("Name in the network") }, supportingContent = { Text(myName) },
                    trailingContent = { if (admin) TextButton(onClick = { renameMe = true }) { Text("Change") } })
                if (!admin) Muted("The network's admin can change it.", Modifier.padding(start = 16.dp, bottom = 8.dp))
                ListItem(colors = clear, headlineContent = { Text("Get messages when the app is closed") },
                    supportingContent = { Text(if (background) "On: Server Link keeps running in the background" else "Off: messages only arrive while the app is open") },
                    trailingContent = {
                        Switch(checked = background, onCheckedChange = {
                            try {
                                context.startActivity(if (!background) Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                    Uri.parse("package:${context.packageName}")) else Intent(android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                            } catch (e: Exception) {
                            }
                        })
                    })
                ListItem(colors = clear, headlineContent = { Text("Notifications") },
                    supportingContent = { Text(if (notify) "On" else "Off: you won't see new messages") },
                    trailingContent = {
                        if (!notify) TextButton(onClick = {
                            context.startActivity(Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                                .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE, context.packageName))
                        }) { Text("Turn on") } else Icon(Icons.Filled.Check, contentDescription = null)
                    })
                ListItem(colors = clear, headlineContent = { Text("Received files") }, supportingContent = { Text("Downloads/Server Link, a folder per sender") })
            }

            SectionTitle("This network")
            InfoCard {
                ListItem(colors = clear, headlineContent = { Text(plan["network"].asMap()["name"].asStr("Your network")) },
                    supportingContent = { Text(if (node.isCreator()) "You made it" else if (admin) "You're one of its admins" else "You're a member") },
                    trailingContent = { if (admin) TextButton(onClick = { renameNet = true }) { Text("Rename") } })
                if (admin) {
                    ListItem(colors = clear, headlineContent = { Text("Messenger for everyone") },
                        trailingContent = { Switch(checked = node.messengerOn(), onCheckedChange = { work({ node.setMessenger(it) }) }) })
                    ListItem(colors = clear, headlineContent = { Text("NAS for everyone") },
                        trailingContent = { Switch(checked = node.nasOn(), onCheckedChange = { work({ node.setNas(it) }) }) })
                }
                ListItem(colors = clear, modifier = Modifier.clickable { leaving = true },
                    headlineContent = { Text(if (node.isCreator()) "Delete the network" else "Leave the network", color = MaterialTheme.colorScheme.error) })
            }

            SectionTitle("Networks on this phone")
            InfoCard {
                for (slot in app.slots()) {
                    val joined = app.nodeOf(slot).network() != null
                    ListItem(colors = clear, modifier = Modifier.clickable { app.switchTo(slot) },
                        leadingContent = { Avatar(app.networkName(slot), 36) },
                        headlineContent = { Text(app.networkName(slot)) },
                        supportingContent = { if (!joined) Text("Not joined yet") },
                        trailingContent = { if (slot == app.current) Icon(Icons.Filled.Check, contentDescription = "Shown now", tint = MaterialTheme.colorScheme.primary) })
                }
                TextButton(onClick = { app.addNetwork() }, modifier = Modifier.padding(start = 8.dp)) { Text("Join or make another network") }
            }

            SectionTitle("About")
            InfoCard {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("Server Link $version", style = MaterialTheme.typography.titleMedium)
                        Muted("Connects this phone to your home network: Messenger and files, and shows what the computers do (NAS, the home AI). " +
                            "Everything is end-to-end encrypted (AES-256), also at home.")
                    }
                }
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
