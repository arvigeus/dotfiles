# FSR 4.1.2 on Radeon RX 6000

Review [AMD’s download terms and license](https://www.amd.com/en/resources/support-articles/release-notes/rn-rad-win-26-10-1.html).
If you agree, run `fsr4 --download --accept-amd-eula` to download Adrenalin
26.10.1, extract only the verified upscaler and discard the installer.

Alternatively, download the Windows driver from that page and run
`fsr4 --install /path/to/driver.exe`. Topgrade also imports the original
filename from Downloads if no provider is installed.

Restart Steam after installing Proton-CachyOS. For a compatible FSR 3.1 game,
select Proton-CachyOS under Compatibility, set launch options to
`fsr4 %command%` and enable FSR in the game. Use the discrete Radeon GPU.
To check activation, try `PROTON_FSR4_INDICATOR=1 fsr4 %command%`.
Remove the launch options to return to the runner's defaults.

Topgrade checks installed providers against Bazzite’s tested version.
Run `fsr4 --check` for the same comparison on demand. Changes are reported
for review. Updating Proton-CachyOS does not replace your DLL.
