import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.lavalink)
}

group = "dev.foxeiz.lavaradio"
version = findProperty("pluginVersion")?.toString() ?: "0.1.0"

lavalinkPlugin {
    name = "lavaradio"
    path = "dev.foxeiz.lavaradio"
    apiVersion = libs.versions.lavalinkApi
    serverVersion = libs.versions.lavalinkApi
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

tasks.withType<JavaCompile>().configureEach {
    options.release.set(17)
}

dependencies {
    compileOnly(libs.lavalink.plugin.api)

    testImplementation(libs.lavalink.plugin.api)
    testImplementation(libs.junit.jupiter)
    testRuntimeOnly(libs.junit.launcher)
}

tasks.test {
    useJUnitPlatform()
}

val copyLocalPlugin by tasks.registering(Copy::class) {
    val targetDir = layout.projectDirectory.dir("../../nameless/command/music/bin/plugins")
    onlyIf { targetDir.dir("..").asFile.exists() }
    from(tasks.named("jar"))
    into(targetDir)
}

tasks.named("build") {
    finalizedBy(copyLocalPlugin)
}
