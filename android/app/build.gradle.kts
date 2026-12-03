plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// The loader and Chris's default client ship inside the app, copied from the
// repo's own loader/ and clients/default/ folders at build time.
val repoRoot = rootProject.projectDir.parentFile
val js8Assets = layout.buildDirectory.dir("generated/js8net-assets")
val copyWebAssets by tasks.registering(Sync::class) {
    from(File(repoRoot, "loader")) { into("web/loader") }
    from(File(repoRoot, "clients/default")) { into("web/default") }
    into(js8Assets)
}

android {
    namespace = "net.js8net.android"
    compileSdk = 35
    ndkVersion = "28.2.13676358"

    defaultConfig {
        applicationId = "net.js8net.android"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86_64") }
        externalNativeBuild {
            cmake {
                arguments += listOf("-DANDROID_STL=c++_shared")
                cppFlags += "-std=c++20"
            }
        }
    }

    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }

    sourceSets["main"].assets.srcDir(js8Assets)

    packaging {
        resources.excludes += listOf("META-INF/INDEX.LIST", "META-INF/io.netty.versions.properties", "META-INF/*.kotlin_module")
    }
}

tasks.named("preBuild") { dependsOn(copyWebAssets) }

dependencies {
    val ktor = "2.3.12"
    implementation("io.ktor:ktor-server-core:$ktor")
    implementation("io.ktor:ktor-server-cio:$ktor")
    implementation("io.ktor:ktor-server-websockets:$ktor")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.7.3")
    implementation("androidx.core:core-ktx:1.12.0")
    implementation("androidx.activity:activity-ktx:1.8.2")
    implementation("com.github.mik3y:usb-serial-for-android:3.7.3")
    implementation("org.slf4j:slf4j-nop:2.0.13")
}
