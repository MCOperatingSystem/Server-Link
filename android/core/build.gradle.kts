plugins {
    id("org.jetbrains.kotlin.jvm")
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}

// A runnable jar with Kotlin inside, for the test against the computers.
// The phone app uses the plain jar (it brings its own Kotlin).
tasks.register<Jar>("fatJar") {
    archiveFileName.set("core-all.jar")
    from(sourceSets.main.get().output)
    manifest { attributes("Main-Class" to "org.mcos.serverlink.core.MainKt") }
    from(configurations.runtimeClasspath.get().map { if (it.isDirectory) it else zipTree(it) })
    duplicatesStrategy = DuplicatesStrategy.EXCLUDE
}
