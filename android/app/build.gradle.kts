plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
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

    buildFeatures {
        compose = true
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    testOptions {
        unitTests.isIncludeAndroidResources = true
    }

    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

dependencies {
    implementation(project(":core"))
    // The screens: Jetpack Compose with Material 3 (the phone's own colours on Android 12+)
    implementation(platform("androidx.compose:compose-bom:2024.12.01"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("com.journeyapps:zxing-android-embedded:4.3.0")  // QR codes: scan (camera) and draw
    implementation("com.google.zxing:core:3.5.3")
    implementation("androidx.activity:activity-compose:1.9.3")
    // screenshots of every screen, on a computer (Robolectric): gradle :app:testDebugUnitTest
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.14.1")
    testImplementation("androidx.compose.ui:ui-test-junit4")
    debugImplementation("androidx.compose.ui:ui-test-manifest")
}

tasks.withType<Test>().configureEach {
    testLogging { exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}
