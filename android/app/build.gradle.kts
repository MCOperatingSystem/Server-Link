plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// The release signing key comes from CI secrets (ANDROID_KEYSTORE = base64 of a .jks,
// ANDROID_KEYSTORE_PASSWORD); without them the APK is signed with the debug key.
val keystoreFile = System.getenv("ANDROID_KEYSTORE_FILE")?.let { file(it) }?.takeIf { it.exists() }

android {
    packaging {
        // (Bouncy Castle's jars each carry these; the app doesn't need them)
        // (Android doesn't use a jar's META-INF/versions classes anyway)
        resources.excludes += setOf("META-INF/versions/**", "META-INF/*.SF", "META-INF/*.DSA", "META-INF/*.RSA",
            "META-INF/*.EC", "META-INF/LICENSE*", "META-INF/NOTICE*")
    }
    namespace = "org.mcos.serverlink"
    compileSdk = 35

    defaultConfig {
        applicationId = "org.mcos.serverlink"
        minSdk = 29
        targetSdk = 35
        versionName = System.getenv("APP_VERSION") ?: "0.0.0"
        // 1.2.3 -> 1002003
        versionCode = versionName!!.split(".").mapNotNull { it.toIntOrNull() }.let {
            (it.getOrElse(0) { 0 } * 1000000 + it.getOrElse(1) { 0 } * 1000 + it.getOrElse(2) { 0 }).coerceIn(1, 2100000000)
        }
    }

    signingConfigs {
        if (keystoreFile != null) {
            create("release") {
                storeFile = keystoreFile
                storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ANDROID_KEY_ALIAS") ?: "server-link"
                keyPassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = if (keystoreFile != null) signingConfigs.getByName("release") else signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

dependencies {
    implementation(project(":core"))
}
