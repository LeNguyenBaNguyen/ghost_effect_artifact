#!/bin/sh
# Create the five virtual devices of the experiments: GX_reframe_A, C, D, E (calendar rigs) and GX_reframe_B (Element).
# All five had the same configuration (config.ini in this folder). Run after `. workspace/env.sh`.
set -eu
: "${ANDROID_AVD_HOME:?source workspace/env.sh first}"
IMG="system-images;android-33;google_apis;arm64-v8a"     # Google APIs ARM64 image, revision 17 in the experiments
sdkmanager "platform-tools" "emulator" "platforms;android-33" "$IMG"
mkdir -p "$ANDROID_AVD_HOME"
for n in A B C D E; do
  echo no | avdmanager create avd -n "GX_reframe_$n" -k "$IMG" -d pixel_6 -p "$ANDROID_AVD_HOME/GX_reframe_$n.avd" --force
  # the hardware overrides appended to config.ini in the experiments
  cat >> "$ANDROID_AVD_HOME/GX_reframe_$n.avd/config.ini" <<CFG
hw.ramSize=4096
hw.cpu.ncore=4
hw.keyboard=yes
hw.gpu.enabled=yes
hw.gpu.mode=host
disk.dataPartition.size=8G
CFG
done
echo "Compare with env/avd/config.ini. The rigs were started headless with -gpu swiftshader_indirect (see workspace/start_rigs3.sh)."
