// Server Link for Android. ":core" is the phone's Server Link in plain Kotlin (tested on a
// computer against the real Python service); ":app" is the Android app around it.
// Build only the core (no Android SDK needed): gradle -PcoreOnly :core:fatJar
val coreOnly = providers.gradleProperty("coreOnly").isPresent
// Google's copy of Maven Central comes first: Maven Central itself sometimes refuses CI
// runners ("429 Too Many Requests").
pluginManagement {
    repositories {
        if (!providers.gradleProperty("coreOnly").isPresent) google()
        maven("https://maven-central.storage-download.googleapis.com/maven2/")
        mavenCentral()
        gradlePluginPortal()
    }
    plugins {
        id("com.android.application") version "8.7.3"
        id("org.jetbrains.kotlin.android") version "2.1.0"
        id("org.jetbrains.kotlin.jvm") version "2.1.0"
        id("org.jetbrains.kotlin.plugin.compose") version "2.1.0"
    }
}
dependencyResolutionManagement {
    repositories {
        if (!coreOnly) google()
        maven("https://maven-central.storage-download.googleapis.com/maven2/")
        mavenCentral()
    }
}
rootProject.name = "server-link-android"
include(":core")
if (!coreOnly) include(":app")
