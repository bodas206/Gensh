plugins {
    id("com.android.application") version "9.0.1"
}

android {
    namespace = "com.gensh.app"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.gensh.app"
        minSdk = 24
        targetSdk = 36
        versionCode = 7
        versionName = "1.6"
    }

    signingConfigs {
        create("release") {
            storeFile = file("gensh-release.keystore")
            storePassword = "gensh2026"
            keyAlias = "gensh"
            keyPassword = "gensh2026"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("androidx.appcompat:appcompat:1.7.1")
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-ktx:1.9.1")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.3")
    implementation("com.google.android.material:material:1.12.0")
}
