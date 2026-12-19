local ADDON_NAME, ns = ...

-- Planted Midnight 12.1 engine defects for the lane reviewer.
function ns.OnChat(self, event, msg, sender)
    if event == "CHAT_MSG_WHISPER" then
        if msg == "hello" then
            ns.Greet(sender)
        end
    end
end

function ns.HealthPercent(unit)
    local hp = UnitHealth(unit)
    if hp > 0 then
        return hp / UnitHealthMax(unit)
    end
    return 0
end

function ns.ItemLabel(id)
    local name = GetItemInfo(id)
    return name or ("item " .. tostring(id))
end

function ns.StartCombatCapture(frame)
    frame:RegisterEvent("COMBAT_LOG_EVENT_UNFILTERED")
end

function ns.IsRetail()
    return WOW_PROJECT_ID == WOW_PROJECT_MAINLINE
end

function ns.IsModern(interface)
    return interface >= 100000
end

function ns.PlayerKey()
    local name, realm = UnitName("player")
    return name, realm
end

function ns.RealmBucket()
    SampleAddonDB.byRealm = SampleAddonDB.byRealm or {}
    return SampleAddonDB.byRealm[GetRealmName()]
end
