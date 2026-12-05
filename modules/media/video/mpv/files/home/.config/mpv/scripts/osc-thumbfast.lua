-- Pass the built-in OSC's local seek previews to the installed thumbfast.
local mp = require "mp"
if not mp.get_property_bool("osc") then return end

local utils = require "mp.utils"
local thumbnail
local preview

local function update()
    if not thumbnail or thumbnail.disabled then return end
    if preview then
        local x = math.max(0, preview.x + (preview.w - thumbnail.width) / 2)
        local y = math.max(0, preview.y + preview.h - thumbnail.height)
        mp.commandv("script-message-to", "thumbfast", "thumb", preview["hover-sec"], x, y)
    else
        mp.commandv("script-message-to", "thumbfast", "clear")
    end
end

mp.register_script_message("thumbfast-info", function(json)
    thumbnail = utils.parse_json(json)
    update()
end)

mp.observe_property("user-data/osc/draw-preview", "native", function(_, value)
    preview = value
    update()
end)
