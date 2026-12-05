#!/usr/bin/env bash
## mpv media player with shaders and plugins
## https://mpv.io/
set -Eeuo pipefail
repo_dir=${DOTFILES_REPO:?}

source "$repo_dir/scripts/config-helpers.sh"

SHADERS_DIR="${MPV_SHADERS_DIR:-/usr/share/mpv-shim-default-shaders/shaders}"
PACK_JSON="${MPV_SHADER_PACK:-/usr/share/mpv-shim-default-shaders/pack-next.json}"
MPV_CONF_DIR="${MPV_CONF_DIR:-$HOME/.config/mpv}"

configure() {
    # Physical GA402RK comparisons found VA-API/OpenGL substantially cheaper
    # than the original Vulkan/software-decoding path for tested H.264 playback.
    # Keep driver and codec discovery automatic.
    if grep -qi ga402rk /sys/class/dmi/id/product_name 2> /dev/null; then
        file_append "${MPV_CONF_DIR}/mpv.conf" << 'EOF'
# GA402RK playback renderer preference
gpu-api=opengl
hwdec=auto-safe
include=/etc/mpv/power-profiles.conf

EOF
    fi
    # Package-owned shader and plugin payloads provide pack-next.json before this
    # configuration phase begins.
    [[ -f $PACK_JSON ]] || {
        printf 'MPV extras package did not install %s\n' "$PACK_JSON" >&2
        return 1
    }

    # Generate mpv profile sections from upstream pack-next.json
    file_append "${MPV_CONF_DIR}/mpv.conf" << 'HEADER'
# Auto-generated from https://github.com/iwalton3/default-shader-pack/blob/master/pack-next.json
HEADER
    # shellcheck disable=SC2016 # jq owns the variables in its program.
    file_append "${MPV_CONF_DIR}/mpv.conf" jq -r --arg sd "${SHADERS_DIR}" '
    .["setting-groups"] as $g |
    .profiles | to_entries[] |
    select((.value.platforms // ["linux"]) | index("linux")) |
    .key as $n | .value as $p |
    ($p["setting-groups"] // []) as $sgs |
    ([($sgs[] | $g[.].shaders // [] | .[])] + ($p.shaders // [])) as $shaders |
    [($sgs[] | $g[.].settings // [] | .[])] as $settings |
    # The shared pack contains Windows-only D3D11 profiles; mpv validates
    # even inactive profiles and reports unsupported options at every launch.
    "[\($n)]",
    "profile=standard",
    ($settings[] |
        "\(.[0] | gsub("_"; "-"))=\(
            if .[1] == true then "yes"
            elif .[1] == false then "no"
            else .[1] | tostring
            end
        )"
    ),
    ($shaders | to_entries[] |
        if .key == 0 then "glsl-shaders=\($sd)/\(.value)"
        else "glsl-shaders-append=\($sd)/\(.value)"
        end
    ),
    ""
' "${PACK_JSON}"

    # Convenience aliases for long profile names
    file_append "${MPV_CONF_DIR}/mpv.conf" << 'EOF'
[fsr]
profile=AMD FidelityFX Super Resolution

[cas]
profile=AMD FidelityFX Contrast Adaptive Sharpening

EOF

    # Resume global options after the generated profile sections.
    file_append "${MPV_CONF_DIR}/mpv.conf" << 'EOF'

[default]
profile=standard

EOF

    # Fill the Shaders submenu in the native context menu.
    # shellcheck disable=SC2016 # jq owns the variables in its program.
    file_write "${MPV_CONF_DIR}/menu.conf" jq -r \
        --rawfile menu "$repo_dir/modules/media/video/mpv/menu.conf" '
    def anime_label:
        {a: "Blurry", b: "Ringing", c: "Sharp", aa: "Blurry+", bb: "Ringing+", ca: "Sharp+"}[.];

    def menu_path:
        if .key | test("^anime4k-(high|fast)-(a|b|c|aa|bb|ca)$") then
            (.key | split("-")[1:]) as [$quality, $mode] |
            ["Anime"] +
            if $quality == "fast" then ["Fast", ($mode | anime_label)]
            elif ($mode | length) == 2 then ["Strong", ($mode[0:1] | anime_label)]
            else [($mode | anime_label)] end
        else
            {
                "AMD FidelityFX Super Resolution": ["FSR"],
                "AMD FidelityFX Contrast Adaptive Sharpening": ["Sharpen"],
                "nvscaler": ["Other", "Nvidia"],
                "generic": ["Neural", "FSRCNNX"],
                "generic-high": ["Neural", "FSRCNNX High"],
                "artcnn": ["Neural", "ArtCNN"],
                "artcnn-sharp": ["Neural", "ArtCNN Sharp"],
                "artcnn-high": ["Neural", "ArtCNN High"],
                "nnedi-high": ["Neural", "NNEDI"],
                "nnedi-very-high": ["Neural", "NNEDI High"]
            }[.key] // [(.value.displayname // .key)]
        end;

    def profile_command($id; $label):
        ($id | if test("^[a-zA-Z0-9_-]+$") then . else tojson end) as $name |
        "apply-profile \($name); show-text \($label | tojson)";

    def menu_lines($indent):
        to_entries[] |
        if (.value | type) == "string" then
            "\($indent)\(.key)\t\(.value)"
        elif (.value | length) > 0 then
            "\($indent)\(.key)", (.value | menu_lines($indent + "\t"))
        else empty end;

    [ .profiles | to_entries[] |
      select((.value.platforms // ["linux"]) | index("linux")) ] |
    reduce .[] as $profile (
        {
            "Standard": profile_command("standard"; "Standard"),
            "FSR": {}, "Neural": {}, "Anime": {}, "Other": {}, "Sharpen": {}
        };
        ($profile | menu_path) as $path |
        ($profile.key | if . == "AMD FidelityFX Super Resolution" then "fsr" else . end) as $id |
        (if $path[0:2] == ["Anime", "Strong"] then $path[-1] + "+" else $path[-1] end) as $label |
        setpath($path; profile_command($id; $label))
    ) |
    [menu_lines("\t")] | join("\n") as $profiles |
    $menu | sub("@shader-profiles@"; $profiles) | rtrimstr("\n")
' "${PACK_JSON}"
}

configure
