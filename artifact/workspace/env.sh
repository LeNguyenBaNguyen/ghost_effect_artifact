# Environment for the GhostEffect device harness. Source it from this folder: cd workspace && . ./env.sh
# Replaces the original env.sh, which held absolute paths of the authors' host. Set the variables below for your host.
export GXW="${GXW:-$PWD}"                                   # this folder (the scripts cd here before sourcing)
export GXOLD="${GXOLD:-$GXW/legacy}"                        # holds testbed/faultproxy.py and runtime/radicale-venv
export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}"   # SDK with the packages of ../env/versions.json
export ANDROID_HOME="$ANDROID_SDK_ROOT"
export ANDROID_AVD_HOME="${ANDROID_AVD_HOME:-$GXW/avd}"     # where ../env/avd/create_avds.sh puts GX_reframe_A..E
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home}"   # OpenJDK 21
export ANDROID_ADB_SERVER_PORT="${ANDROID_ADB_SERVER_PORT:-5047}"         # a private adb server, as in the experiments
export PATH="$ANDROID_SDK_ROOT/platform-tools:$ANDROID_SDK_ROOT/cmdline-tools/latest/bin:$ANDROID_SDK_ROOT/emulator:$JAVA_HOME/bin:$PATH"
mkdir -p "$GXW/logs"
