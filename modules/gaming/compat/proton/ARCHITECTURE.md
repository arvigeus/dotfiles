# FSR provider updates

Follow [Bazzite's provider recipe](https://github.com/ublue-os/bazzite/blob/main/system_files/desktop/shared/usr/share/ublue-os/just/99-bazzite-fsr4.just)
for the driver version and DLL fingerprint. The MD5 comparison identifies the
expected build. It cannot authenticate a download. Use AMD's official package.

When updating, check [Proton-CachyOS release notes](https://github.com/CachyOS/proton-cachyos/releases)
for path overrides and model support. Update the fingerprint, version messages
and download link together. Import the driver twice and confirm that an unrelated
archive leaves the previous DLL intact. Check the watermark and compare frame
times in the same game scene with and without the wrapper before changing defaults.

Topgrade runs `fsr4 --update`. Without a local provider or a matching installer
it exits before making any requests. The remote recipe is parsed as data only.
Keep the AMD release page and installer filename in sync with the local pin.
A new Windows driver alone does not imply a new FSR build.
