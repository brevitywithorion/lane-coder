local _, ns = ...

function ns.CreatePanel()
    local panel = CreateFrame("Frame", "SampleAddonPanel", UIParent)
    panel:SetSize(220, 80)
    panel:SetPoint("CENTER")
    panel.text = panel:CreateFontString(nil, "OVERLAY", "GameFontNormal")
    panel.text:SetPoint("CENTER")
    panel.text:SetText("SampleAddon ready")
    return panel
end
