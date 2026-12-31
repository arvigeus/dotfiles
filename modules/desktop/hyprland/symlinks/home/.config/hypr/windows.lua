-- Center native floating windows; leave XWayland popup positions to their apps.
hl.window_rule({
    name = "center-floating-windows",
    match = { float = true, xwayland = false },
    center = true,
})

-- PiP placement overrides centering. Use the target size in move expressions,
-- since window_w/window_h still describe the original client size at this point.
hl.window_rule({
    name = "firefox-picture-in-picture",
    match = {
        class = "^(firefox|org.mozilla.firefox)$",
        title = "^Picture-in-Picture$",
    },
    float = true,
    pin = true,
    size = { 480, 270 },
    move = { "monitor_w-480-20", "monitor_h-270-20" },
})

-- Drawers slide in QML; a compositor layer fade would animate them a second time.
-- Keep this scoped to category drawers so launcher/bar/tooltip motion is unchanged.
hl.layer_rule({
    name = "desktop-drawer-motion",
    match = { namespace = "^desktop-drawer$" },
    no_anim = true,
})

-- Tag desktop games for the shell. Keep title-specific exceptions here.
local games = {
    { name = "proton", match = { xdg_tag = "proton-game" } },
    { name = "steam", match = { initial_class = "^steam_app_[0-9]+$" } },
    { name = "gamescope", match = { class = "^gamescope$" } },
    -- { name = "example", match = { class = "^ExampleGame$" }, no_vrr = true },
}
for _, game in ipairs(games) do
    hl.window_rule({
        name = "desktop-game-" .. game.name,
        match = game.match,
        tag = "+desktop-game",
        content = "game",
        no_vrr = game.no_vrr,
    })
end
