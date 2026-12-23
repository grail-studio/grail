plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

// Where updates come from: GitHub Releases of this public repository.
val grailRepo: String = providers.gradleProperty("grail.repo").get()
val grailVersionName: String = providers.gradleProperty("grail.versionName").get()
val grailVersionCode: Int = providers.gradleProperty("grail.versionCode").get().toInt()

// Release signing comes from the environment (CI secrets), never the repo.
// Without it a release build is signed with the debug key.
val releaseKeystore: String? = System.getenv("GRAIL_KEYSTORE_FILE")?.takeIf { it.isNotBlank() && file(it).exists() }

android {
    namespace = "app.grail.android"
    compileSdk = 35

    // Grail's words in other languages, shared with the server and the
    // iPhone app (server/locales, see server/i18n.py).
    sourceSets["main"].assets.srcDir("../../server/locales")

    defaultConfig {
        applicationId = "app.grail.android"
        minSdk = 26
        targetSdk = 35
        versionCode = grailVersionCode
        versionName = grailVersionName
        buildConfigField("String", "GRAIL_REPO", "\"$grailRepo\"")
    }

    signingConfigs {
        if (releaseKeystore != null) {
            create("release") {
                storeFile = file(releaseKeystore)
                storePassword = System.getenv("GRAIL_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("GRAIL_KEY_ALIAS")
                keyPassword = System.getenv("GRAIL_KEY_PASSWORD") ?: System.getenv("GRAIL_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    lint {
        // Media3's caches, downloads and OkHttp source are @UnstableApi:
        // the app opts in knowingly (pinned Media3 version).
        disable += "UnsafeOptInUsageError"
        abortOnError = false
    }
    packaging {
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    debugImplementation("androidx.compose.ui:ui-tooling")

    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-process:2.8.7")
    implementation("androidx.navigation:navigation-compose:2.8.5")

    val media3 = "1.4.1"
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-session:$media3")
    implementation("androidx.media3:media3-datasource-okhttp:$media3")
    implementation("com.google.guava:guava:33.3.1-android")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-guava:1.9.0")

    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("io.coil-kt:coil-compose:2.7.0")
}
