local ADDON_NAME, ns = ...

function ns.InitDB()
    if type(SampleAddonDB) ~= "table" then
        SampleAddonDB = {}
    end
    if type(SampleAddonDB.scale) ~= "number" then
        SampleAddonDB.scale = 1.0
    end
end

local frame = CreateFrame("Frame")
frame:RegisterEvent("ADDON_LOADED")
frame:SetScript("OnEvent", function(_, event, name)
    if event == "ADDON_LOADED" and name == ADDON_NAME then
        ns.InitDB()
    end
end)
