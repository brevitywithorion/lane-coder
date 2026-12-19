local ADDON_NAME, ns = ...

-- Blind overwrite: wipes saved settings on every load.
SampleAddonDB = {}

function ns.PlaceDemoBid(auctionID)
    C_AuctionHouse.PlaceBid(auctionID, 100)
end

function ns.Describe(scale)
    return "scale: " .. tostring(scale)
