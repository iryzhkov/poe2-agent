-- poe2-agent bridge for Path of Building (PoE2).
--
-- Runs PoB's calculation engine headless and answers JSON requests, one per line on stdin.
-- Start it with the working directory set to the PoB "src" directory:
--   cd <pob2>/src && luajit <path>/bridge.lua
--
-- Each request is {"id": ..., "cmd": "...", "params": {...}}.
-- Each response is one line on stdout that starts with RESPONSE_PREFIX, followed by
-- {"id": ..., "ok": true, "result": ...} or {"id": ..., "ok": false, "error": "..."}.
-- PoB's own console output is redirected to stderr so it cannot corrupt the protocol.

local RESPONSE_PREFIX = "\30POE2AGENT "
local stdout = io.stdout
local stderr = io.stderr

print = function(...)
	local parts = {}
	for i = 1, select("#", ...) do
		parts[i] = tostring((select(i, ...)))
	end
	stderr:write(table.concat(parts, "\t"), "\n")
end

package.path = "../runtime/lua/?.lua;../runtime/lua/?/init.lua;" .. package.path

-- The same start-up sequence as PoB's HeadlessWrapper.lua, without its interactive error prompt.
-- Current PoB keeps its headless graphics stubs in _SimpleGraphic.def.lua. Older releases define
-- them inline at the top of HeadlessWrapper.lua, so for those the part before it starts PoB is run.
local function loadGraphicsStubs()
	local stubs = io.open("_SimpleGraphic.def.lua", "r")
	if stubs then
		stubs:close()
		dofile("_SimpleGraphic.def.lua")
		return
	end
	local wrapper = assert(io.open("HeadlessWrapper.lua", "r"), "PoB has neither _SimpleGraphic.def.lua nor HeadlessWrapper.lua")
	local text = wrapper:read("*a")
	wrapper:close()
	local cut = text:find('dofile%("Launch.lua"%)')
	assert(cut, "HeadlessWrapper.lua does not start PoB in a recognised way")
	text = text:sub(1, cut - 1):gsub("^#[^\n]*", "")
	assert(loadstring(text, "=HeadlessWrapper stubs"))()
end

function GetVirtualScreenSize()
	return 1920, 1080
end

-- Older wrappers keep the main object and callbacks in locals; use globals in every version.
__callbackTable__ = {}
function SetCallback(name, func)
	__callbackTable__[name] = func
end
function GetCallback(name)
	return __callbackTable__[name]
end
function SetMainObject(object)
	__mainObject__ = object
end
function runCallback(name, ...)
	if __callbackTable__[name] then
		return __callbackTable__[name](...)
	elseif __mainObject__ and __mainObject__[name] then
		return __mainObject__[name](__mainObject__, ...)
	end
end

local baseRequire = require
function require(name)
	-- PoB only needs lcurl for its own downloads; Python does all networking.
	if name == "lcurl.safe" then
		return nil
	end
	return baseRequire(name)
end

local dkjson = require("dkjson")

local function respond(obj)
	stdout:write(RESPONSE_PREFIX, dkjson.encode(obj), "\n")
	stdout:flush()
end

local function promptReason(message)
	message = tostring(message):gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", "")
	return message:match("In '[^']+': ([^\n]+)") or message
end

local started, reason = pcall(function()
	loadGraphicsStubs()
	dofile("Launch.lua")
	runCallback("OnInit")
	runCallback("OnFrame")
end)
local prompt = __mainObject__ and __mainObject__.promptMsg
if not started or prompt or not __mainObject__ then
	local detail = promptReason(not started and reason or prompt or "PoB did not initialise its main object")
	stderr:write(detail, "\n")
	respond({ id = 0, ok = false, error = "PoB failed to start: " .. detail })
	os.exit(1)
end

-- PoB's own version sets the metatable before it fills the copy. A class object's parent proxies
-- forward new keys to the original object, so the copy then writes into the table it is reading and,
-- depending on the table's order in memory, never ends. Attribute passives are copied this way when
-- a build loads.
if type(copyTableSafe) == "function" then
	local function copyInto(tbl, noRecurse, preserveMeta, seen)
		local out = {}
		if not noRecurse then seen[tbl] = out end
		for key, value in next, tbl do
			if not noRecurse and type(value) == "table" then
				value = seen[value] or copyInto(value, false, preserveMeta, seen)
			end
			out[key] = value
		end
		return preserveMeta and setmetatable(out, getmetatable(tbl)) or out
	end
	function copyTableSafe(tbl, noRecurse, preserveMeta)
		return copyInto(tbl, noRecurse, preserveMeta, {})
	end
end

local main = __mainObject__.main

local function getBuild()
	return main.modes["BUILD"]
end

---------------------------------------------------------------------------
-- Helpers
---------------------------------------------------------------------------

local function matchesWords(text, query)
	for word in query:gmatch("%S+") do
		if not text:find(word, 1, true) then return false end
	end
	return true
end

local function stripColors(text)
	if type(text) ~= "string" then
		return text
	end
	return (text:gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", ""))
end

-- Convert a Lua value into something JSON can carry: drops functions, cycles and deep nesting.
local function plain(value, depth, seen)
	depth = depth or 0
	local kind = type(value)
	if kind == "number" then
		if value ~= value or value == math.huge or value == -math.huge then
			return tostring(value)
		end
		return value
	elseif kind == "string" then
		return stripColors(value)
	elseif kind == "boolean" then
		return value
	elseif kind ~= "table" then
		return nil
	end
	if depth > 6 then
		return "<depth limit>"
	end
	seen = seen or {}
	if seen[value] then
		return "<cycle>"
	end
	seen[value] = true
	local result = {}
	if #value > 0 then
		for i = 1, #value do
			local item = plain(value[i], depth + 1, seen)
			if item == nil then
				item = "<" .. type(value[i]) .. ">"
			end
			result[i] = item
		end
	else
		for key, item in pairs(value) do
			if type(key) == "string" or type(key) == "number" then
				local converted = plain(item, depth + 1, seen)
				if converted ~= nil then
					result[tostring(key)] = converted
				end
			end
		end
	end
	seen[value] = nil
	return result
end

local function scalars(tbl)
	local result = {}
	for key, value in pairs(tbl or {}) do
		local kind = type(value)
		if type(key) == "string" and (kind == "number" or kind == "boolean" or kind == "string") then
			result[key] = plain(value)
		end
	end
	return result
end

local skillTypeNames
local function skillTypeName(value)
	if not skillTypeNames then
		skillTypeNames = {}
		for name, id in pairs(SkillType) do
			skillTypeNames[id] = name
		end
	end
	return skillTypeNames[value] or tostring(value)
end

local function typeSetNames(types)
	local names = {}
	for id, enabled in pairs(types or {}) do
		if enabled then
			names[#names + 1] = skillTypeName(id)
		end
	end
	table.sort(names)
	return names
end

-- Skill type expressions are postfix lists such as {Spell, Attack, OR}.
local function typeExpressionNames(expression)
	local names = {}
	for _, id in ipairs(expression or {}) do
		names[#names + 1] = skillTypeName(id)
	end
	return names
end

local function checkPrompt()
	if __mainObject__.promptMsg then
		error("PoB reported an error: " .. promptReason(__mainObject__.promptMsg), 0)
	end
end

local function runFrame()
	runCallback("OnFrame")
	checkPrompt()
end

local function clearRadiusCache()
	for _, cache in pairs(GlobalCache and GlobalCache.cachedData or {}) do
		if type(cache) == "table" then cache.radiusJewelData = nil end
	end
end

local function isGrantedGem(group, gem)
	return gem.fromItem or gem.fromTree or gem.sourceLevel or (group.source and group.gemList[1] == gem)
end

local function grantedLevels(build)
	local levels = {}
	for groupIndex, group in ipairs(build.skillsTab.socketGroupList) do
		for gemIndex, gem in ipairs(group.gemList) do
			if isGrantedGem(group, gem) then
				levels[groupIndex .. ":" .. gemIndex .. ":" .. (gem.skillId or gem.nameSpec or "")] = gem.level
			end
		end
	end
	return levels
end

local function sameScalars(before, after)
	for key, value in pairs(before or {}) do
		local kind = type(value)
		if (kind == "number" or kind == "boolean" or kind == "string") and value == value
			and value ~= (after or {})[key] then return false end
	end
	return true
end

local function alignBreakdown(build)
	local tab = build.calcsTab
	local index = build.mainSocketGroup
	local group = build.skillsTab.socketGroupList[index]
	if not tab.input or not group then return end
	local active = group.mainActiveSkill or 1
	local changed = tab.input.skill_number ~= index or group.mainActiveSkillCalcs ~= active
	tab.input.skill_number = index
	group.mainActiveSkillCalcs = active
	local skill = tab.mainEnv and tab.mainEnv.player.mainSkill
	local effect = skill and skill.activeEffect
	local instance = effect and effect.srcInstance
	if instance and effect.statSet then
		local id = effect.grantedEffect.id
		local selected = effect.statSet.index
		instance.statSetCalcs = instance.statSetCalcs or {}
		changed = changed or (instance.statSetCalcs[id] or 1) ~= selected
		instance.statSetCalcs[id] = selected
	end
	if changed and tab.calcs and tab.calcs.buildOutput then
		tab.calcsEnv = tab.calcs.buildOutput(build, "CALCS")
		tab.calcsOutput = tab.calcsEnv.player.output
	end
end
local function recalc()
	local build = getBuild()
	local levels, output = grantedLevels(build), build.calcsTab.mainOutput
	build.agentUnsettled = nil
	for _ = 1, 5 do
		-- The UI refreshes these counts when gem controls change.
		if build.skillsTab.UpdateGlobalGemCountAssignments then build.skillsTab:UpdateGlobalGemCountAssignments() end
		clearRadiusCache()
		build.buildFlag = true
		runFrame()
		local current, after = grantedLevels(build), build.calcsTab.mainOutput
		if not next(levels) and not next(current) then return end
		-- PoB picks granted gem levels using the preceding pass's attributes.
		if sameScalars(levels, current) and sameScalars(current, levels)
			and sameScalars(output, after) and sameScalars(after, output)
			and sameScalars(output and output.Minion, after and after.Minion)
			and sameScalars(after and after.Minion, output and output.Minion) then return end
		levels, output = current, after
	end
	build.agentUnsettled = true
end

local function requireBuild()
	local build = getBuild()
	if not build or not build.spec or not build.calcsTab or not build.calcsTab.mainOutput then
		error("No build is loaded. Load a build first.")
	end
	return build
end

local OFFENCE_KEYS = {
	"TotalDPS", "CombinedDPS", "FullDPS", "AverageHit", "AverageDamage", "AverageBurstDamage",
	"Speed", "HitSpeed", "HitChance", "CritChance", "CritMultiplier", "CritEffect",
	"TotalDot", "TotalDotDPS", "BleedDPS", "IgniteDPS", "PoisonDPS", "WithBleedDPS",
	"WithIgniteDPS", "WithPoisonDPS", "CullingDPS", "ReservationDPS",
	"ProjectileCount", "AreaOfEffectRadius", "AreaOfEffectRadiusMetres", "Duration", "Cooldown",
	"ManaCost", "LifeCost", "ManaPerSecondCost", "EnemyCurseLimit",
}

local DEFENCE_KEYS = {
	"Life", "LifeUnreserved", "EnergyShield", "Mana", "ManaUnreserved", "Spirit", "SpiritUnreserved",
	"Armour", "Evasion", "Ward",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
	"FireResistOverCap", "ColdResistOverCap", "LightningResistOverCap", "ChaosResistOverCap",
	"BlockChance", "SpellBlockChance", "MeleeEvadeChance", "ProjectileEvadeChance",
	"DeflectChance", "DeflectEffect", "PhysicalDamageReduction",
	"TotalEHP", "PhysicalMaximumHitTaken", "FireMaximumHitTaken", "ColdMaximumHitTaken",
	"LightningMaximumHitTaken", "ChaosMaximumHitTaken",
	"LifeRegenRecovery", "ManaRegenRecovery", "EnergyShieldRegenRecovery", "EnergyShieldRecharge",
	"LifeLeechGainRate", "NetLifeRegen", "NetManaRegen",
	"Str", "Dex", "Int", "EffectiveMovementSpeedMod", "MovementSpeedMod",
}

local MINION_METRICS = {}
for _, key in ipairs({
	"TotalDPS", "CombinedDPS", "AverageHit", "AverageDamage", "AverageBurstDamage",
	"Speed", "HitSpeed", "HitChance", "CritChance", "CritMultiplier", "CritEffect",
	"TotalDot", "TotalDotDPS", "BleedDPS", "IgniteDPS", "PoisonDPS", "WithBleedDPS",
	"WithIgniteDPS", "WithPoisonDPS", "CullingDPS",
}) do
	MINION_METRICS[key] = true
end

local function metricValue(output, key)
	if MINION_METRICS[key] and output.Minion and (output.CombinedDPS or 0) == 0 then
		return output.Minion[key], "minion"
	end
	return output[key]
end

local function metricNumber(output, key)
	local value = metricValue(output, key)
	return tonumber(value) or 0
end

local function pick(output, keys)
	local result = {}
	for _, key in ipairs(keys) do
		local value = metricValue(output, key)
		local kind = type(value)
		if kind == "number" or kind == "boolean" or kind == "string" then
			result[key] = plain(value)
		end
	end
	return result
end

local function gemStuddedWarning(env, spec)
	if not env or not env.modDB or not env.modDB.multipliers then return nil end
	local mult = env.modDB.multipliers
	local counts = { mult.RedSupportGems or 0, mult.GreenSupportGems or 0, mult.BlueSupportGems or 0 }
	local max = math.max(unpack(counts))
	local colors, active = {}, {}
	for i, color in ipairs({ "Red", "Green", "Blue" }) do
		if counts[i] == max then
			colors[#colors + 1] = color:lower()
			if env.modDB.conditions["MostNumerous" .. color .. "SocketedSupports"] then
				active[#active + 1] = color:lower()
			end
		end
	end
	if #colors < 2 or #active ~= 1 then return nil end
	for _, node in pairs(env.allocNodes or spec.allocNodes) do
		if node.dn == "Gem Studded" then
			return "Gem Studded: " .. table.concat(colors, ", ") .. " tie for the most socketed supports. PoB applies only " .. active[1] .. "."
		end
	end
end

local function warningLines(build, env)
	local control = build.controls and build.controls.warnings
	local lines = {}
	for _, line in ipairs(control and control.lines or {}) do lines[#lines + 1] = stripColors(line) end
	local note = gemStuddedWarning(env, build.spec)
	if note then lines[#lines + 1] = note end
	if build.agentUnsettled then lines[#lines + 1] = "PoB's granted skills and output did not settle after five passes." end
	return lines
end

local function buildWarnings(build)
	return warningLines(build, build.calcsTab.mainEnv)
end

local function newWarnings(before, after)
	local known, added = {}, {}
	for _, line in ipairs(before) do known[line] = true end
	for _, line in ipairs(after) do
		if not known[line] then
			added[#added + 1] = line
			known[line] = true
		end
	end
	return #added > 0 and added or nil
end

-- Render a calculator override's warnings with PoB's sidebar code. A few versions
-- send socket and augment warnings directly to the main environment during setup.
local function warningPreview(build, override, calc, full)
	if override.repItem and override.repItem.type == "Jewel" then clearRadiusCache() end
	local tab = build.calcsTab
	local engine, mainEnv = tab.calcs, tab.mainEnv
	local control = build.controls and build.controls.warnings
	local statBox = build.controls and build.controls.statBox
	if not (engine and engine.initEnv and engine.perform and mainEnv and control and statBox
		and build.AddDisplayStatList and build.InsertItemWarnings and mainEnv.itemWarnings) then
		return calc(override, full), {}
	end
	local savedItems, savedLines, savedStats = mainEnv.itemWarnings, control.lines, statBox.list
	mainEnv.itemWarnings, control.lines, statBox.list = {}, {}, {}
	local ok, output, lines = pcall(function()
		local env = engine.initEnv(build, "CALCULATOR", override)
		env.override = override
		engine.perform(env)
		for key, extra in pairs(mainEnv.itemWarnings) do
			env.itemWarnings[key] = env.itemWarnings[key] or {}
			for _, entry in ipairs(extra) do table.insert(env.itemWarnings[key], entry) end
		end
		tab.mainEnv = env
		if env.minion then build:AddDisplayStatList(build.minionDisplayStats, env.minion, "minion") end
		build:AddDisplayStatList(build.displayStats, env.player, "player")
		build:InsertItemWarnings()
		return env.player.output, warningLines(build, env)
	end)
	tab.mainEnv, mainEnv.itemWarnings, control.lines, statBox.list = mainEnv, savedItems, savedLines, savedStats
	if not ok then error(output, 0) end
	if full then output = calc(override, true) end
	return output, lines
end

local function costWarnings(output)
	local found = {}
	local pools = {
		Mana = output.ManaCostPayablePool or ((output.ManaUnreserved or 0)
			+ (output.EnergyShieldProtectsMana and (output.EnergyShield or 0) or 0)),
		Life = output.LifeUnreserved or output.Life,
		ES = output.EnergyShield,
	}
	for _, resource in ipairs({ "Mana", "Life", "ES" }) do
		local cost, pool = output[resource .. "Cost"], pools[resource]
		local key = resource .. "CostWarningList"
		if type(output[key]) == "table" and #output[key] > 0 then
			found[key] = plain(output[key])
		elseif cost and pool and cost > pool then
			local name = resource == "ES" and "Energy Shield" or resource
			found[key] = { string.format("%s cost %g exceeds the payable pool of %g.", name, cost, pool) }
		end
	end
	for _, key in ipairs({ "LifePercentCostPercentCostWarningList", "ManaPercentCostPercentCostWarningList" }) do
		if type(output[key]) == "table" and #output[key] > 0 then found[key] = plain(output[key]) end
	end
	return found
end

local function gemRequirements(gem, output)
	local missing = {}
	for _, attr in ipairs({ "Str", "Dex", "Int" }) do
		local amount = math.ceil((gem["req" .. attr] or 0) - (output[attr] or 0))
		if amount > 0 then missing[attr] = amount end
	end
	return next(missing) and missing or nil
end

local function gemRequirementWarnings(build)
	local output = build.calcsTab.mainOutput
	local warnings = {}
	for _, group in ipairs(build.skillsTab.socketGroupList) do
		if group.enabled ~= false then
			for _, gem in ipairs(group.gemList) do
				if gem.enabled ~= false and gem.gemData then
					local attrs = gemRequirements(gem, output)
					local levels = gem.gemData.grantedEffect.levels or {}
					local levelData = levels[gem.level]
					local level = levelData and levelData.levelRequirement
					local required = level and level > build.characterLevel and level or nil
					if attrs or required then
						warnings[#warnings + 1] = {
							gem = gem.nameSpec, missingAttributes = attrs, requiresLevel = required,
							warning = required and (gem.nameSpec .. " cannot be used until character level " .. required .. ".") or nil,
						}
					end
				end
			end
		end
	end
	return #warnings > 0 and warnings or nil
end

local function statSets(effect)
	local sets = {}
	local selected = effect.statSet and effect.statSet.index or 1
	for index, set in ipairs(effect.grantedEffect.statSets or {}) do
		sets[index] = { index = index, label = stripColors(set.label or ("Set " .. index)) }
	end
	return sets, sets[selected]
end

-- Ascendancy passives that grant a skill, by skill name. PoB lists every skill a Djinn can have,
-- including those whose passive is not allocated.
local grantingPassives = setmetatable({}, { __mode = "k" })
local function missingPassive(spec, skillName)
	local granting = grantingPassives[spec.tree]
	if not granting then
		granting = {}
		for _, node in pairs(spec.tree.nodes) do
			for _, line in ipairs(node.ascendancyName and node.sd or {}) do
				local name = line:match("^Grants Skill: (.+)$")
				if name then granting[name] = node end
			end
		end
		grantingPassives[spec.tree] = granting
	end
	local node = granting[skillName]
	return node and not spec.allocNodes[node.id] and node.dn or nil
end

-- The skills a minion can use. PoB calculates one at a time.
local function minionSkills(build, skill)
	local minion = skill.minion
	local rows, selected = {}, nil
	for index, active in ipairs(minion and minion.activeSkillList or {}) do
		local effect = active.activeEffect
		local level = (effect.grantedEffect.levels or {})[effect.level] or {}
		local sets, set = statSets(effect)
		rows[index] = { index = index, name = effect.grantedEffect.name, statSets = #sets > 1 and sets or nil,
			statSet = #sets > 1 and set or nil, cooldown = level.cooldown, storedUses = level.storedUses,
			requiresPassive = missingPassive(build.spec, effect.grantedEffect.name) }
		if active == minion.mainSkill then selected = rows[index] end
	end
	return rows, selected
end

local function describeMainSkill(build)
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	if not skill or not skill.activeEffect then
		return nil
	end
	local effect = skill.activeEffect
	local info = {
		name = effect.grantedEffect.name,
		id = effect.grantedEffect.id,
		socketGroup = build.mainSocketGroup,
		level = effect.level,
		quality = effect.quality,
		skillTypes = typeSetNames(skill.skillTypes),
		supports = {},
	}
	local _, selected = statSets(effect)
	info.statSet = selected
	local _, minionSkill = minionSkills(build, skill)
	if minionSkill then
		info.minionSkill = minionSkill
		if minionSkill.requiresPassive then
			info.minionSkillWarning = minionSkill.name .. " needs the passive " .. minionSkill.requiresPassive .. ", which is not allocated."
		end
	end
	-- What the skill that deals the damage needs, in the game's words and PoB's flags.
	local used = skill.minion and skill.minion.mainSkill or skill
	local usedEffect = used.activeEffect.grantedEffect
	info.description = usedEffect.description
	info.damageIsPerUse = used.skillData and used.skillData.showAverage and true or nil
	local weapons = effect.grantedEffect.weaponTypes
	info.needsEmptyMainHand = weapons and weapons.None and next(weapons) == "None" and not next(weapons, "None") or nil
	local types, skillData = skill.skillTypes or {}, skill.skillData or {}
	if skill.triggeredBy or skillData.triggered or skillData.triggeredByUnique
		or types[SkillType.Triggered] or types[SkillType.InbuiltTrigger] or effect.grantedEffect.triggered then
		info.triggered = true
		local rate = build.calcsTab.mainOutput.SkillTriggerRate
		if type(rate) == "number" and rate > 0 then
			info.triggerRate = rate
		else
			info.triggerWarning = "PoB has no trigger rate. DPS and spend per second do not model trigger frequency."
		end
	end
	if skill.skillPartName then
		info.part = stripColors(skill.skillPartName)
	end
	for _, other in ipairs(skill.effectList or {}) do
		if other.grantedEffect and other.grantedEffect.support then
			info.supports[#info.supports + 1] = other.grantedEffect.name
		end
	end
	return info
end

local function isStartNode(node)
	return node.type == "ClassStart" or node.type == "AscendClassStart"
end

local function nodePointCost(node)
	if isStartNode(node) or node.isFreeAllocate ~= nil or (node.ascendancyName and node.isMultipleChoiceOption) then
		return 0
	end
	return 1
end

local function countPoints(spec)
	if spec.CountAllocNodes then return spec:CountAllocNodes() end
	local regular, ascendancy = 0, 0
	for _, node in pairs(spec.allocNodes) do
		if node.ascendancyName then
			ascendancy = ascendancy + nodePointCost(node)
		else
			regular = regular + nodePointCost(node)
		end
	end
	return regular, ascendancy
end

local function pointsUsed(spec)
	local regular, ascendancy, secondary, _, first, second = countPoints(spec)
	return { passive = regular, ascendancy = ascendancy, secondaryAscendancy = secondary,
		weaponSet1 = first, weaponSet2 = second }
end

local function ascendancyNames(spec)
	local function startName(ascendancy)
		local node = ascendancy and spec.nodes[ascendancy.startNodeId]
		return node and node.ascendancyName
	end
	return startName(spec.curAscendClass) or spec.curAscendClassName,
		startName(spec.curSecondaryAscendClass) or spec.curSecondaryAscendClassName
end

local function ownAscendancy(spec, name)
	local primary, secondary = ascendancyNames(spec)
	return not name or name == primary or name == secondary
end

local function unlockReason(spec, node)
	local constraint = node.unlockConstraint
	if not constraint then return nil end
	if not ownAscendancy(spec, constraint.ascendancy)
		and constraint.ascendancy ~= spec.curAscendClassName
		and constraint.ascendancy ~= spec.curSecondaryAscendClassName then
		return "Requires the " .. constraint.ascendancy .. " ascendancy."
	end
	for _, id in ipairs(constraint.nodes or {}) do
		if not spec.allocNodes[id] then
			local prerequisite = spec.nodes[id]
			return "Requires " .. (prerequisite and prerequisite.dn or tostring(id)) .. "."
		end
	end
end

local function nodeRef(node)
	return { id = node.id, name = node.dn }
end

-- Paths from PoB are stored target first. The bridge applies its allocation rules
-- before exposing a path or sending its nodes to a calculator.
local function passiveRoute(spec, node, fromNode)
	if not ownAscendancy(spec, node.ascendancyName) then
		return nil, nil, "Requires the " .. node.ascendancyName .. " ascendancy."
	end
	local reason = unlockReason(spec, node)
	if reason then return nil, nil, reason end
	if spec.allocNodes[node.id] and not fromNode then return {}, 0 end
	if not fromNode and isStartNode(node) then return nil, nil, "This is a class start." end
	if #(node.intuitiveLeapLikesAffecting or {}) > 0 then
		return { node }, nodePointCost(node)
	end
	local path = node.path
	if not fromNode and path and spec.GetEffectiveAllocationPath then
		path = spec:GetEffectiveAllocationPath(node)
	end
	if not path then return nil, nil, "The node cannot be connected to the tree." end
	local cost = 0
	for _, step in ipairs(path) do
		local missing = unlockReason(spec, step)
		if missing then return nil, nil, missing end
		if not ownAscendancy(spec, step.ascendancyName) then
			return nil, nil, "Requires the " .. step.ascendancyName .. " ascendancy."
		end
		if not spec.allocNodes[step.id] then cost = cost + nodePointCost(step) end
	end
	return path, cost
end

local function pathRefs(path)
	local result = {}
	for index = #path, 1, -1 do
		result[#result + 1] = nodeRef(path[index])
	end
	return result
end

local getConfigOptions -- defined in the Configuration section below
local configByTrigger

local function passiveDetails(node)
	local uncalculated, granted, config = {}, {}, {}
	if not configByTrigger then
		configByTrigger = {}
		for _, option in ipairs(getConfigOptions()) do
			for _, key in ipairs({ "ifCond", "ifEnemyCond", "ifMinionCond", "ifFlag", "ifMod", "ifMult" }) do
				local triggers = option[key]
				if type(triggers) == "string" then triggers = { triggers } end
				for _, trigger in ipairs(triggers or {}) do
					if option.label then configByTrigger[trigger] = stripColors(option.label) end
				end
			end
		end
	end
	for index, line in ipairs(node.sd or {}) do
		local parsed = node.mods and node.mods[index]
		if line ~= "" and line ~= " " and (not parsed or (not parsed.combined and (not parsed.list or parsed.extra))) then
			uncalculated[#uncalculated + 1] = stripColors(line)
		end
		for _, mod in ipairs(parsed and parsed.list or {}) do
			if mod.name == "ExtraSkill" and type(mod.value) == "table" then
				local skill = data.skills[mod.value.skillId]
				if skill then granted[skill.name] = true end
			end
			local function include(trigger)
				local label = configByTrigger[trigger]
				if label then config[label] = true end
			end
			include(mod.name)
			include(mod.name:match("^[^:]+:(.+)$"))
			for _, tag in ipairs(mod) do
				if tag.type == "Condition" or tag.type == "ActorCondition" or tag.type == "Multiplier" then
					include(tag.var)
					for _, var in ipairs(tag.varList or {}) do include(var) end
				end
			end
		end
	end
	local function names(set)
		local rows = {}
		for name in pairs(set) do rows[#rows + 1] = name end
		table.sort(rows)
		return #rows > 0 and rows or nil
	end
	return #uncalculated > 0 and uncalculated or nil, names(granted), names(config)
end

local function nodeInfo(spec, node, withStats)
	local path, cost, reason = passiveRoute(spec, node)
	local info = {
		id = node.id,
		name = node.dn,
		type = node.type,
		allocated = spec.allocNodes[node.id] ~= nil,
		ascendancy = node.ascendancyName,
		pathCost = cost,
		reachable = path ~= nil,
		reason = reason,
		weaponSet = node.allocMode and node.allocMode > 0 and node.allocMode or nil,
	}
	if node.isAttribute then
		info.isAttribute = true
	end
	if withStats ~= false then
		info.stats = plain(node.sd)
		info.notCalculated, info.grantedSkills, info.configuration = passiveDetails(node)
	end
	return info
end

local function findNode(spec, ref)
	local wanted = tostring(ref):lower()
	local number = wanted:gsub("^node%-", "")
	local node = spec.nodes[tonumber(number) or -1]
	if node then
		return node
	end
	local best
	for _, candidate in pairs(spec.nodes) do
		if candidate.stringId and candidate.stringId:lower() == wanted then return candidate end
		if candidate.dn and candidate.dn:lower() == wanted then
			local cost = candidate.path and candidate.pathDist or math.huge
			local bestCost = best and best.path and best.pathDist or math.huge
			if not best or cost < bestCost or (cost == bestCost and candidate.id < best.id) then
				best = candidate
			end
		end
	end
	if not best then
		local names = {}
		for _, candidate in pairs(spec.nodes) do
			if candidate.dn and #wanted >= 3 and candidate.dn:lower():find(wanted:sub(1, 3), 1, true) then
				names[candidate.dn] = true
			end
		end
		local candidates = {}
		for name in pairs(names) do candidates[#candidates + 1] = name end
		table.sort(candidates)
		local hint = #candidates > 0 and (" Nearby names: " .. table.concat(candidates, ", ", 1, math.min(8, #candidates)))
			or " Use tree_search to find valid names or IDs."
		error("Unknown passive node: " .. tostring(ref) .. "." .. hint)
	end
	return best
end

local function metricDeltas(base, output, metrics)
	local deltas = {}
	for _, metric in ipairs(metrics) do
		local before, beforeSource = metricValue(base, metric)
		local after, afterSource = metricValue(output, metric)
		if before == nil and after == nil
			and not isValueInTable(OFFENCE_KEYS, metric) and not isValueInTable(DEFENCE_KEYS, metric) then
			error("Unknown or unavailable metric: " .. tostring(metric) .. ". Use build_output for metrics calculated for this build.")
		end
		local unavailable = before == nil and after == nil
		before, after = tonumber(before) or 0, tonumber(after) or 0
		deltas[metric] = {
			beforeSource = beforeSource,
			afterSource = afterSource,
			before = before,
			after = after,
			delta = after - before,
			percent = before ~= 0 and (after - before) / math.abs(before) * 100 or nil,
			warning = unavailable and "PoB did not calculate this metric." or nil,
		}
	end
	return deltas
end

-- Every scalar output whose value changed, for "what changed?" answers.
-- Recovery minus spend per second for the main skill's resource costs. Positive is sustainable.
local function resourceMargins(output)
	local function n(key) return tonumber(output[key]) or 0 end
	-- Net regeneration is only present in some builds; fall back to plain regeneration.
	local function regen(net, plainKey) return output[net] ~= nil and n(net) or n(plainKey) end
	return {
		Mana = regen("NetManaRegen", "ManaRegenRecovery") + n("ManaLeechGainRate") + n("ManaRecoupRecoveryAvg") - n("ManaPerSecondCost"),
		Life = regen("NetLifeRegen", "LifeRegenRecovery") + n("LifeLeechGainRate") + n("LifeRecoupRecoveryAvg") - n("LifePerSecondCost"),
		ES = regen("NetEnergyShieldRegen", "EnergyShieldRegenRecovery") + n("EnergyShieldLeechGainRate") - n("ESPerSecondCost"),
	}
end

local function appendWarnings(warnings, extra)
	for _, line in ipairs(extra or {}) do warnings[#warnings + 1] = line end
	return warnings
end

local function whatifWarnings(base, output, unsupported)
	local warnings = {}
	for _, element in ipairs({ "Fire", "Cold", "Lightning", "Chaos" }) do
		local resist = output[element .. "Resist"]
		local missing = output["Missing" .. element .. "Resist"]
		if type(resist) == "number" and type(missing) == "number" and missing > 0 then
			warnings[#warnings + 1] = element .. " resistance is " .. missing .. " points below its cap."
		end
	end
	for _, names in ipairs({ { "Str", "Strength" }, { "Dex", "Dexterity" }, { "Int", "Intelligence" } }) do
		local have, need = output[names[1]], output["Req" .. names[1]]
		if type(have) == "number" and type(need) == "number" and have < need then
			warnings[#warnings + 1] = names[2] .. " is short by " .. (need - have) .. "."
		end
	end
	local old, new = resourceMargins(base), resourceMargins(output)
	for _, resource in ipairs({ "Mana", "Life" }) do
		if new[resource] < old[resource] - 0.05 then
			warnings[#warnings + 1] = string.format("%s sustain falls from %.1f to %.1f per second.", resource, old[resource], new[resource])
		end
	end
	if unsupported and #unsupported > 0 then
		warnings[#warnings + 1] = "PoB could not read " .. #unsupported .. " item modifier line(s)."
	end
	return warnings
end

local function changedScalars(base, output)
	local changes = {}
	local function compare(key)
		local after, afterSource = metricValue(output, key)
		local before, beforeSource = metricValue(base, key)
		if type(before) == "number" and type(after) == "number"
			and math.abs(after - before) > 1e-9 * math.max(1, math.abs(before)) then
			changes[key] = { before = plain(before), after = plain(after),
				beforeSource = beforeSource, afterSource = afterSource }
		end
	end
	for key in pairs(output) do
		if type(key) == "string" and not MINION_METRICS[key] then compare(key) end
	end
	for key in pairs(MINION_METRICS) do compare(key) end
	return changes
end

local function miscCalculator(build, useFullDPS)
	local calcFunc, base = build.calcsTab:GetMiscCalculator()
	if useFullDPS then
		base = calcFunc({}, true)
	end
	return calcFunc, base
end

local function findGem(name, allowMissing, preferSupport)
	local wanted = tostring(name):lower()
	local matches, hints = {}, {}
	local bestRank = 4
	for id, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		if id:lower() == wanted then return gem, id end
		if effect and not effect.hidden and gem.name then
			local lower = gem.name:lower()
			local at = wanted ~= "" and lower:find(wanted, 1, true)
			if at then
				local rank = lower == wanted and 1 or (at == 1 and 2 or 3)
				if rank < bestRank then
					matches, bestRank = {}, rank
				end
				if rank == bestRank then
					matches[#matches + 1] = { gem = gem, id = id, support = effect.support or false }
				end
			elseif #wanted >= 3 and lower:find(wanted:sub(1, 3), 1, true) then
				hints[gem.name] = true
			end
		end
	end
	table.sort(matches, function(a, b)
		if a.gem.name ~= b.gem.name then return a.gem.name < b.gem.name end
		if a.support ~= b.support then return a.support == (preferSupport == true) end
		local aDefault, bDefault = a.id == a.gem.gameId, b.id == b.gem.gameId
		if aDefault ~= bDefault then return aDefault end
		return a.id < b.id
	end)
	local first, last = matches[1], matches[#matches]
	if first and (bestRank == 1 or first.gem.name == last.gem.name) then
		-- The caller can prefer the support when the socket group already has an active gem.
		return first.gem, first.id
	end
	if first then
		local options, seen = {}, {}
		for _, match in ipairs(matches) do
			if not seen[match.gem.name] then
				seen[match.gem.name] = true
				options[#options + 1] = match.gem.name
			end
		end
		error("Ambiguous gem '" .. tostring(name) .. "'. Matches: " .. table.concat(options, ", ", 1, math.min(15, #options)))
	end
	if allowMissing then return nil end
	local options = {}
	for hint in pairs(hints) do options[#options + 1] = hint end
	table.sort(options)
	local hint = #options > 0 and (" Close names: " .. table.concat(options, ", ", 1, math.min(8, #options))) or " Use gem_search to find valid names and IDs."
	error("Unknown gem: " .. tostring(name) .. "." .. hint)
end

local function findGrantedEffect(name)
	local gem, gemId = findGem(name, true)
	if gem and gem.grantedEffect then
		return gem.grantedEffect, gem, gemId
	end
	local wanted = tostring(name):lower()
	local ids = {}
	for id, effect in pairs(data.skills) do
		if id:lower() == wanted then return effect, nil end
		if effect.name and effect.name:lower() == wanted then ids[#ids + 1] = id end
	end
	table.sort(ids)
	if #ids == 1 then return data.skills[ids[1]], nil end
	if #ids > 1 then
		error("Ambiguous skill '" .. tostring(name) .. "'. Use a skill ID: " .. table.concat(ids, ", "))
	end
	findGem(name)
	error("Unknown skill or gem: " .. tostring(name))
end

local function statSetInfo(statSet, level)
	local info = { label = statSet.label, constantStats = {}, stats = {} }
	for _, pair in ipairs(statSet.constantStats or {}) do
		info.constantStats[pair[1]] = pair[2]
	end
	local levelData = statSet.levels and statSet.levels[level]
	for index, statName in ipairs(statSet.stats or {}) do
		if levelData and levelData[index] ~= nil then
			info.stats[statName] = levelData[index]
		else
			info.stats[statName] = true
		end
	end
	if statSet.baseFlags then
		info.baseFlags = plain(statSet.baseFlags)
	end
	return info
end

local function grantedEffectInfo(effect, level)
	level = level or 20
	local info = {
		id = effect.id,
		name = effect.name,
		description = effect.description,
		support = effect.support or false,
		castTime = effect.castTime,
		skillTypes = typeSetNames(effect.skillTypes),
		qualityStats = plain(effect.qualityStats),
		level = level,
		levelData = plain(effect.levels and effect.levels[level]),
		statSets = {},
	}
	if effect.support then
		info.requireSkillTypes = typeExpressionNames(effect.requireSkillTypes)
		info.addSkillTypes = typeExpressionNames(effect.addSkillTypes)
		info.excludeSkillTypes = typeExpressionNames(effect.excludeSkillTypes)
	end
	for index, statSet in ipairs(effect.statSets or {}) do
		info.statSets[index] = statSetInfo(statSet, level)
	end
	return info
end

-- A stand-in for an active skill, so support compatibility can be checked without a build.
local function fakeActiveSkill(effect)
	local actor = {}
	actor.enemy = { player = actor }
	return {
		activeEffect = { grantedEffect = effect, gemData = true },
		skillTypes = effect.skillTypes or {},
		minionSkillTypes = effect.minionSkillTypes,
		actor = actor,
	}
end

---------------------------------------------------------------------------
-- Commands
---------------------------------------------------------------------------

local commands = {}

function commands.ping()
	return { pong = true }
end

local function frameBuild(name, xml)
	if GlobalCache and GlobalCache.cachedData then
		wipeGlobalCache()
	end
	main:SetMode("BUILD", false, name, xml)
	runFrame()
end

local function integerInRange(value, low, high, label)
	if type(value) ~= "number" or value % 1 ~= 0 or value < low or value > high then
		error(label .. " must be an integer from " .. low .. " to " .. high)
	end
	return value
end

local function namedChoice(choices, name, label)
	local names = {}
	for id, choice in pairs(choices) do
		if choice.name:lower() == name:lower() then return id end
		names[#names + 1] = choice.name
	end
	table.sort(names)
	error("Unknown " .. label .. ": " .. name .. ". Valid names: " .. table.concat(names, ", "))
end

function commands.new_build(params)
	local level = integerInRange(params.level or 1, 1, 100, "Character level")
	frameBuild("New build")
	local build = requireBuild()
	local spec = build.spec
	local classId = params.className and namedChoice(spec.tree.classes, params.className, "class") or spec.curClassId
	local ascendancyId = params.ascendancy and namedChoice(spec.tree.classes[classId].classes, params.ascendancy, "ascendancy") or 0
	if classId ~= spec.curClassId then spec:SelectClass(classId) end
	if ascendancyId ~= spec.curAscendClassId then spec:SelectAscendClass(ascendancyId) end
	build.characterLevel = level
	build.characterLevelAutoMode = false
	build.controls.characterLevel:SetText(level)
	recalc()
	return commands.summary()
end

function commands.load_xml(params)
	if type(params.xml) ~= "string" or params.xml == "" then
		error("load_xml needs the build XML in params.xml")
	end
	local document, parseError = common.xml.ParseXML(params.xml)
	local db = document and document[1]
	if not db or db.elem ~= "PathOfBuilding2" then
		error("Invalid Path of Building 2 XML. " .. tostring(parseError or ""))
	end
	for _, section in ipairs(db) do
		if type(section) == "table" and section.elem == "Tree" then
			for _, spec in ipairs(section) do
				local version = type(spec) == "table" and spec.elem == "Spec" and spec.attrib.treeVersion
				if version and not isValueInTable(treeVersionList, version) then
					error("Tree version " .. version .. " needs a newer Path of Building. Run data_update.")
				end
			end
		end
	end
	frameBuild(params.name or db.attrib.buildName or "Imported build", params.xml)
	if next(grantedLevels(getBuild())) then recalc() end
	return commands.summary()
end

-- Load a character in the shape returned by GGG's character API (an object with equipment and passives).
function commands.load_character_json(params)
	if type(params.json) ~= "string" or params.json == "" then
		error("load_character_json needs the character JSON text in params.json")
	end
	local decoded = dkjson.decode(params.json)
	if type(decoded) ~= "table" then
		error("Character JSON could not be decoded")
	end
	local character = decoded.character or decoded
	frameBuild(params.name or character.name or "Imported character")
	local build = getBuild()
	build.importTab:ImportPassiveTreeAndJewels(character)
	build.calcsTab:BuildOutput()
	build.importTab:ImportItemsAndSkills(character)
	recalc()
	return commands.summary()
end

-- Resolve game metadata IDs with the same gem catalog PoB uses when loading XML.
function commands.build_import_catalog()
	local gems = {}
	for id, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		local support = effect and effect.support or false
		if effect and not effect.hidden and gem.gameId and not (gem.tags and gem.tags.meta)
			and (support or gem.Tier or gem.tier) then
			gems[#gems + 1] = {
				gameId = gem.gameId, gemId = gem.gameId, variantId = gem.variantId or "",
				skillId = gem.grantedEffectId or effect.id, name = gem.name, support = support,
				level = support and 1 or (gem.naturalMaxLevel or gem.Tier or gem.tier),
				preferred = id == gem.gameId,
			}
		end
	end
	table.sort(gems, function(a, b)
		if a.preferred ~= b.preferred then return not a.preferred end
		return a.variantId < b.variantId
	end)
	return { treeVersion = latestTreeVersion, defaultClass = "Witch", gems = gems }
end

function commands.export_xml()
	local build = requireBuild()
	return { xml = build:SaveDB("code"), name = build.buildName }
end

local function enemyInfo(build)
	local env = build.calcsTab.mainEnv
	local input = env.configInput or build.configTab.input
	return {
		level = env.enemyLevel or build.configTab.enemyLevel,
		boss = input.enemyIsBoss or "None",
		resistancePenalty = input.resistancePenalty or -60,
	}
end

function commands.summary()
	local build = requireBuild()
	alignBreakdown(build)
	local output = build.calcsTab.mainOutput
	local mainPoints, ascendancyPoints, secondary, _, first, second = countPoints(build.spec)
	return {
		character = {
			class = build.spec.curClassName,
			ascendancy = build.spec.curAscendClassName,
			level = build.characterLevel,
			passivePointsUsed = mainPoints,
			ascendancyPointsUsed = ascendancyPoints,
			secondaryAscendancyPointsUsed = secondary,
			weaponSet1PointsUsed = first,
			weaponSet2PointsUsed = second,
		},
		treeVersion = build.spec.treeVersion,
		latestTreeVersion = latestTreeVersion,
		mainSkill = describeMainSkill(build),
		enemy = enemyInfo(build),
		gemRequirements = gemRequirementWarnings(build),
		offence = pick(output, OFFENCE_KEYS),
		damageSource = select(2, metricValue(output, "CombinedDPS")),
		warnings = buildWarnings(build),
		defence = pick(output, DEFENCE_KEYS),
	}
end

function commands.output(params)
	local build = requireBuild()
	local output = build.calcsTab.mainOutput
	local result = { player = scalars(output) }
	if type(output.Minion) == "table" then
		result.minion = scalars(output.Minion)
	end
	if params and params.hands then
		result.mainHand = scalars(output.MainHand)
		result.offHand = scalars(output.OffHand)
	end
	return result
end

function commands.breakdown(params)
	local build = requireBuild()
	alignBreakdown(build)
	local stat = params.stat
	local skill = describeMainSkill(build)
	local env = build.calcsTab.calcsEnv or build.calcsTab.mainEnv
	local breakdown = env and env.player and env.player.breakdown
	if not breakdown then
		error("PoB has not produced breakdowns for this build")
	end
	if stat and breakdown[stat] then
		return { skill = skill, stat = stat, breakdown = plain(breakdown[stat]) }
	end
	local keys = {}
	for key in pairs(breakdown) do
		keys[#keys + 1] = key
	end
	table.sort(keys)
	if stat then
		error("No breakdown for " .. tostring(stat) .. ". Valid stats for this build: " .. table.concat(keys, ", "))
	end
	return { skill = skill, available = keys }
end

function commands.mod_sources(params)
	local build = requireBuild()
	local env = build.calcsTab.mainEnv
	local store, cfg
	if params.scope and not isValueInTable({ "player", "enemy", "skill" }, params.scope) then
		error("Unknown modifier scope. Valid scopes: player, enemy, skill.")
	end
	if params.scope == "player" then
		store = env.player.modDB
	elseif params.scope == "enemy" then
		store = env.enemyDB
	else
		local skill = env.player.mainSkill
		store = skill.skillModList
		cfg = skill.skillCfg
	end
	local modType = params.type
	if modType and not isValueInTable({ "BASE", "INC", "MORE", "FLAG", "LIST", "OVERRIDE" }, modType) then
		error("Unknown modifier type. Valid types: BASE, INC, MORE, FLAG, LIST, OVERRIDE.")
	end
	local rows = {}
	for _, row in ipairs(store:Tabulate(modType, cfg, params.name)) do
		local mod = row.mod
		rows[#rows + 1] = {
			value = plain(row.value),
			type = mod.type,
			source = stripColors(mod.source),
			flags = mod.flags,
			keywordFlags = mod.keywordFlags,
			tags = plain(mod[1] and { mod[1], mod[2], mod[3] } or nil),
		}
	end
	if #rows == 0 then
		error("No " .. (modType or "matching") .. " modifier named '" .. tostring(params.name) .. "' in this scope. Use stat_breakdown to find the stats PoB calculates.")
	end
	local result = { name = params.name, type = modType, rows = rows }
	if modType == "BASE" or modType == "INC" then
		result.sum = store:Sum(modType, cfg, params.name)
	elseif modType == "MORE" then
		result.multiplier = store:More(cfg, params.name)
	elseif modType == "FLAG" then
		result.flag = store:Flag(cfg, params.name)
	end
	return result
end

function commands.skills()
	local build = requireBuild()
	alignBreakdown(build)
	local groups = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		local gems = {}
		for gemIndex, gem in ipairs(group.gemList) do
			local effect = gem.gemData and gem.gemData.grantedEffect
			gems[gemIndex] = {
				name = gem.nameSpec,
				id = gem.gemId,
				level = gem.level,
				quality = gem.quality,
				enabled = gem.enabled,
				support = effect and effect.support or false,
				valid = gem.gemData ~= nil,
			}
		end
		local activeSkills = {}
		for skillIndex, skill in ipairs(group.displaySkillList or {}) do
			local parts
			local effect = skill.activeEffect.grantedEffect
			if effect.parts then
				parts = {}
				for partIndex, part in ipairs(effect.parts) do
					parts[partIndex] = stripColors(part.name)
				end
			end
			local sets, selected = statSets(skill.activeEffect)
			local used, usedSelected = minionSkills(build, skill)
			activeSkills[skillIndex] = {
				index = skillIndex, name = effect.name, parts = parts,
				statSets = sets, statSet = selected,
				minionSkills = #used > 0 and used or nil, minionSkill = usedSelected and usedSelected.name,
			}
		end
		groups[#groups + 1] = {
			index = index,
			label = stripColors(group.displayLabel or group.label),
			slot = group.slot,
			enabled = group.enabled,
			includeInFullDPS = group.includeInFullDPS or false,
			isMain = index == build.mainSocketGroup,
			mainActiveSkill = group.mainActiveSkill,
			gems = gems,
			activeSkills = activeSkills,
		}
	end
	return { groups = groups, gemRequirements = gemRequirementWarnings(build) }
end

local function setMinionSkill(effect, index, statSet)
	local source, id = effect.srcInstance, effect.grantedEffect.id
	for _, suffix in ipairs({ "", "Calcs" }) do
		source["skillMinionSkill" .. suffix] = index
		if statSet then
			local key = "skillMinionSkillStatSetIndexLookup" .. suffix
			source[key] = source[key] or {}
			source[key][id] = source[key][id] or {}
			source[key][id][index] = statSet
		end
	end
end

local function findMinionSkill(build, skill, wanted, statSet)
	local rows = skill and minionSkills(build, skill) or {}
	local found = rows[tonumber(wanted)]
	local choices = {}
	for _, row in ipairs(rows) do
		if row.name:lower() == tostring(wanted):lower() then found = row end
		choices[#choices + 1] = row.index .. " (" .. row.name .. ")"
	end
	if not found or not skill.activeEffect.srcInstance then
		error("Unknown minion skill. Valid minion skills: " .. (#choices > 0 and table.concat(choices, ", ") or "none"))
	end
	if not statSet then return found.index end
	local sets = {}
	for _, set in ipairs(found.statSets or { { index = 1, label = found.name } }) do
		if set.index == tonumber(statSet) or set.label:lower() == tostring(statSet):lower() then return found.index, set.index end
		sets[#sets + 1] = set.index .. " (" .. set.label .. ")"
	end
	error("Unknown stat set for " .. found.name .. ". Valid stat sets: " .. table.concat(sets, ", "))
end

local function selectMainSkill(build, group, activeIndex, part, statSet, minionSkill)
	local socketGroup = build.skillsTab.socketGroupList[group]
	if not socketGroup then
		error("No socket group " .. tostring(group))
	end
	local skills = socketGroup.displaySkillList or {}
	local active = activeIndex or socketGroup.mainActiveSkill or 1
	local skill = skills[active]
	if activeIndex and not skill then
		local choices = {}
		for index, candidate in ipairs(skills) do
			choices[#choices + 1] = index .. " (" .. candidate.activeEffect.grantedEffect.name .. ")"
		end
		error("Unknown active skill. Valid skills: " .. (#choices > 0 and table.concat(choices, ", ") or "none"))
	end
	if minionSkill then
		local index, set = findMinionSkill(build, skill, minionSkill, statSet or part)
		setMinionSkill(skill.activeEffect, index, set)
		part, statSet = nil, nil
	end
	local availableSets = skill and statSets(skill.activeEffect) or {}
	if type(part) == "string" and not tonumber(part) and not statSet then
		statSet, part = part, nil
	elseif tonumber(part) then
		part = tonumber(part)
		if not statSet and not (skill and (skill.activeEffect.grantedEffect.parts or {})[part]) and availableSets[part] then
			statSet, part = part, nil
		end
	end
	if type(statSet) == "string" then
		local label = statSet
		statSet = tonumber(label)
		if not statSet then
			for _, set in ipairs(availableSets) do
				if set.label:lower() == label:lower() then statSet = set.index; break end
			end
		end
		statSet = statSet or label
	end
	if statSet then
		local statSets = skill and skill.activeEffect.grantedEffect.statSets or {}
		if not statSets[statSet] or not skill.activeEffect.srcInstance then
			local choices = {}
			for index, choice in ipairs(statSets) do
				choices[#choices + 1] = index .. (choice.label and (" (" .. stripColors(choice.label) .. ")") or "")
			end
			error("Unknown stat set. Valid stat sets: " .. (#choices > 0 and table.concat(choices, ", ") or "none"))
		end
	end
	if part then
		local parts = skill and skill.activeEffect.grantedEffect.parts or {}
		if not parts[part] or not skill.activeEffect.srcInstance then
			local choices = {}
			for index, choice in ipairs(parts) do
				choices[#choices + 1] = index .. " (" .. stripColors(choice.name) .. ")"
			end
			error("Unknown skill part. Valid parts: " .. (#choices > 0 and table.concat(choices, ", ") or "none"))
		end
		skill.activeEffect.srcInstance.skillPart = part
	end
	if statSet then
		local source = skill.activeEffect.srcInstance
		source.statSet = source.statSet or {}
		source.statSet[skill.activeEffect.grantedEffect.id] = statSet
	end
	build.mainSocketGroup = group
	if activeIndex then socketGroup.mainActiveSkill = activeIndex end
	recalc()
end

function commands.set_main_skill(params)
	local build = requireBuild()
	selectMainSkill(build, params.group, params.activeSkill, params.part, params.statSet, params.minionSkill)
	return commands.summary()
end

function commands.all_skills()
	local build = requireBuild()
	local originalGroup = build.mainSocketGroup
	local rows, choices = {}, {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		if group.enabled then
			for skillIndex, skill in ipairs(group.displaySkillList or {}) do
				local effect = skill.activeEffect
				local variants = {}
				local used = effect.srcInstance and minionSkills(build, skill) or {}
				if #used > 1 or (used[1] and used[1].statSets) then
					for _, minionSkill in ipairs(used) do
						for _, set in ipairs(minionSkill.statSets or { {} }) do
							variants[#variants + 1] = { minionSkill = minionSkill, statSet = set.index and set }
						end
					end
				else
					for _, set in ipairs(statSets(effect)) do variants[#variants + 1] = { statSet = set } end
				end
				if #variants == 0 then variants[1] = {} end
				choices[#choices + 1] = {
					group = group, index = index, skillIndex = skillIndex, effect = effect, variants = variants,
				}
			end
		end
	end
	for _, choice in ipairs(choices) do
		local group, effect = choice.group, choice.effect
		local originalActive = group.mainActiveSkill
		local instance = effect.srcInstance
		local saved = {}
		local fields = { "statSet", "skillMinionSkill", "skillMinionSkillCalcs",
			"skillMinionSkillStatSetIndexLookup", "skillMinionSkillStatSetIndexLookupCalcs" }
		for _, field in ipairs(instance and fields or {}) do
			local value = instance[field]
			saved[field] = type(value) == "table" and copyTable(value) or value
		end
		for _, variant in ipairs(choice.variants) do
			if instance and variant.minionSkill then
				setMinionSkill(effect, variant.minionSkill.index, variant.statSet and variant.statSet.index)
			elseif instance and variant.statSet then
				instance.statSet = copyTable(saved.statSet or {})
				instance.statSet[effect.grantedEffect.id] = variant.statSet.index
			end
			local ok, err = pcall(selectMainSkill, build, choice.index, choice.skillIndex)
			local row = {
				group = choice.index, activeSkill = choice.skillIndex, name = effect.grantedEffect.name,
				statSet = variant.statSet,
			}
			if variant.minionSkill then
				row.minionSkill, row.cooldown = variant.minionSkill.name, variant.minionSkill.cooldown
				row.storedUses, row.requiresPassive = variant.minionSkill.storedUses, variant.minionSkill.requiresPassive
			end
			if ok then
				local selected = describeMainSkill(build)
				row.triggerWarning = selected and selected.triggerWarning
				row.triggered = selected and selected.triggered
				row.offence = pick(build.calcsTab.mainOutput, {
					"TotalDPS", "CombinedDPS", "AverageHit", "Speed", "TotalDotDPS", "IgniteDPS",
					"BleedDPS", "PoisonDPS", "CritChance", "HitChance", "Cooldown",
				})
				row.damageSource = select(2, metricValue(build.calcsTab.mainOutput, "CombinedDPS"))
			else
				row.error = tostring(err)
			end
			rows[#rows + 1] = row
		end
		for _, field in ipairs(instance and fields or {}) do instance[field] = saved[field] end
		group.mainActiveSkill = originalActive
	end
	build.mainSocketGroup = originalGroup
	recalc()
	return { skills = rows }
end

function commands.main_skill_stats()
	local build = requireBuild()
	local skill = build.calcsTab.mainEnv.player.mainSkill
	if not skill then
		error("The build has no main skill")
	end
	local effect = skill.activeEffect
	local info = grantedEffectInfo(effect.grantedEffect, effect.level)
	info.quality = effect.quality
	info.skillData = scalars(skill.skillData)
	info.projectileCountMod = skill.skillModList:Sum("BASE", skill.skillCfg, "ProjectileCount")
	info.output = pick(build.calcsTab.mainOutput, OFFENCE_KEYS)
	info.resource = pick(build.calcsTab.mainOutput, { "ManaCost", "LifeCost", "ESCost", "ManaPerSecondCost" })
	-- Constant stats of every support on the skill, so mechanic models can see procs PoB ignores.
	info.supports = {}
	for _, other in ipairs(skill.effectList or {}) do
		local granted = other.grantedEffect
		if granted and granted.support then
			local stats = {}
			for _, statSet in ipairs(granted.statSets or {}) do
				for _, pair in ipairs(statSet.constantStats or {}) do
					stats[pair[1]] = pair[2]
				end
			end
			info.supports[#info.supports + 1] = { id = granted.id, name = granted.name, constantStats = stats }
		end
	end
	return info
end

local function validateGemValues(spec, effect)
	if spec.level ~= nil then
		local maxLevel = 1
		for level in pairs(effect and effect.levels or {}) do
			if type(level) == "number" then maxLevel = math.max(level, maxLevel) end
		end
		integerInRange(spec.level, 1, maxLevel, "Gem level")
	end
	if spec.quality ~= nil then integerInRange(spec.quality, 0, 100, "Gem quality") end
	if spec.enabled ~= nil and type(spec.enabled) ~= "boolean" then
		error("Gem enabled must be true or false")
	end
end

local function gemEffect(instance)
	return instance.grantedEffect or (instance.gemData and instance.gemData.grantedEffect)
end

local stageGemLevel

local function gemInstance(spec, gem, id, characterLevel)
	return {
		nameSpec = gem.name,
		gemId = id,
		level = spec.level or stageGemLevel(gem, characterLevel, {}, {}),
		quality = spec.quality or 0,
		enabled = spec.enabled ~= false,
		count = 1,
		corrupted = false,
		corruptLevel = 0,
		enableGlobal1 = true,
		enableGlobal2 = true,
	}
end

-- Apply gem changes to one socket group. Returns a function that undoes them.
local function changeGems(build, params)
	local group = build.skillsTab.socketGroupList[params.group]
	if not group then
		error("No socket group " .. tostring(params.group))
	end
	local saved = group.gemList
	local savedFields, newList, edits, notes = {}, {}, {}, {}
	local validNames = {}
	for _, gem in ipairs(saved) do
		validNames[#validNames + 1] = gem.nameSpec
	end
	local function matchesIn(list, name)
		local wanted = tostring(name):lower()
		local matches = {}
		for _, gem in ipairs(list) do
			if (gem.nameSpec or ""):lower() == wanted or (gem.gemId or ""):lower() == wanted then
				matches[#matches + 1] = gem
			end
		end
		if #matches == 0 then
			error("No gem '" .. tostring(name) .. "' in that socket group. Gems: " .. table.concat(validNames, ", "))
		end
		return matches
	end
	local removed = {}
	for _, name in ipairs(params.remove or {}) do
		for _, gem in ipairs(matchesIn(saved, name)) do removed[gem] = true end
	end
	for _, gem in ipairs(saved) do
		if not removed[gem] then newList[#newList + 1] = gem end
	end
	for _, change in ipairs(params.set or {}) do
		for _, gem in ipairs(matchesIn(newList, change.name)) do
			local edit = change
			if change.level ~= nil and isGrantedGem(group, gem) then
				notes[#notes + 1] = "PoB sets the level of " .. gem.nameSpec .. " because it is a granted skill. The requested level was ignored."
				edit = { quality = change.quality, enabled = change.enabled }
			end
			validateGemValues(edit, gemEffect(gem))
			edits[#edits + 1] = {gem = gem, change = edit}
		end
	end
	local hasActive = false
	for _, instance in ipairs(newList) do
		local effect = gemEffect(instance)
		if effect and not effect.support then hasActive = true end
	end
	local added = {}
	for _, spec in ipairs(params.add or {}) do
		if type(spec) == "string" then spec = { name = spec } end
		local gem, id = findGem(spec.name, false, hasActive)
		validateGemValues(spec, gem.grantedEffect)
		newList[#newList + 1] = gemInstance(spec, gem, id, build.characterLevel)
		local support = gem.grantedEffect.support or false
		added[#added + 1] = { name = gem.name, id = id, support = support }
		hasActive = hasActive or not support
	end
	for _, edit in ipairs(edits) do
		local gem, change = edit.gem, edit.change
		if not savedFields[gem] then
			savedFields[gem] = { level = gem.level, quality = gem.quality, enabled = gem.enabled }
		end
		if change.level ~= nil then gem.level = change.level end
		if change.quality ~= nil then gem.quality = change.quality end
		if change.enabled ~= nil then gem.enabled = change.enabled end
	end
	group.gemList = newList
	build.skillsTab:ProcessSocketGroup(group)
	return function()
		group.gemList = saved
		for gem, fields in pairs(savedFields) do
			gem.level, gem.quality, gem.enabled = fields.level, fields.quality, fields.enabled
		end
		build.skillsTab:ProcessSocketGroup(group)
	end, added, notes
end

function commands.gem_whatif(params)
	local build = requireBuild()
	local before = build.calcsTab.mainOutput
	local warningsBefore = buildWarnings(build)
	local undo, added, notes = changeGems(build, params)
	local ok, err = pcall(recalc)
	local after = build.calcsTab.mainOutput
	local mainSkill = describeMainSkill(build)
	local warnings = newWarnings(warningsBefore, buildWarnings(build))
	local requirements = gemRequirementWarnings(build)
	undo()
	recalc()
	if not ok then
		error(err)
	end
	return {
		gemRequirements = requirements,
		costWarnings = costWarnings(after),
		summary = metricDeltas(before, after, params.metrics or { "CombinedDPS", "TotalDPS", "AverageHit", "Speed", "ManaCost", "TotalEHP" }),
		warnings = appendWarnings(appendWarnings(whatifWarnings(before, after), warnings), notes),
		mainSkillAfter = mainSkill,
		addedGems = added,
		changed = params.detail == "full" and changedScalars(before, after) or nil,
	}
end

function commands.gem_apply(params)
	local build = requireBuild()
	local _, added, notes = changeGems(build, params)
	build.skillsTab:AddUndoState()
	recalc()
	local result = commands.summary()
	result.addedGems = added
	result.warnings = appendWarnings(result.warnings, notes)
	return result
end

function commands.add_socket_group(params)
	local build = requireBuild()
	local group = { label = "", enabled = true, set1 = true, set2 = true, gemList = {} }
	local hasActive, minions = false, {}
	for text in tostring(params.text or ""):gmatch("[^\r\n]+") do
		local line = text:match("^%s*(.-)%s*$")
		local label = line:match("^Label:%s*(.*)")
		local slot = line:match("^Slot:%s*(.+)")
		local weaponSet = line:match("^Weapon Set:%s*Set ([12])$")
		if label then
			group.label = label
		elseif slot then
			group.slot = slot
		elseif weaponSet then
			group.set1, group.set2 = weaponSet == "1", weaponSet == "2"
		elseif line ~= "" and not line:match("^Weapon Set:%s*Both") then
			local skillId, explicit = line:match("^skillId:(%S+)%s+(.+)")
			line = explicit or line
			local name, level, quality, tail = line:match("^(.-)%s+(%d+)/(%d+)%s*(.*)$")
			name = name or line
			local minionType, minionName = name:match("^(.-):%s*(.+)$")
			local list
			if minionType == "Spectre" or minionType == "Companion" then
				list = minionType == "Spectre" and build.spectreList or build.beastList
				name = minionType == "Spectre" and "Summon Spectre" or "Tamed Companion"
			end
			local forced = skillId and data.skills[skillId]
			local forcedGem = forced and data.gemForSkill[forced]
			if skillId and not forcedGem then error("Unknown gem skill ID: " .. skillId) end
			local gem, id = findGem(forcedGem or name, false, hasActive)
			local spec = {level = tonumber(level), quality = tonumber(quality)}
			local state, count, corruption, corruptLevel = (tail or ""):match("^(%u*)%s*([%d%.]*)%s*(C?)%s*([+%-]?%d*)$")
			if not state or (state ~= "" and state ~= "DISABLED") or (count ~= "" and not tonumber(count)) then
				error("Invalid gem line. Use 'Name level/quality', optionally followed by DISABLED, count and corruption.")
			end
			spec.enabled = state ~= "DISABLED"
			validateGemValues(spec, gem.grantedEffect)
			local instance = gemInstance(spec, gem, id, build.characterLevel)
			instance.count = tonumber(count) or 1
			instance.corrupted, instance.corruptLevel = corruption == "C", tonumber(corruptLevel) or 0
			if list then
				for monsterId, monster in pairs(data.spectres or {}) do
					if monster.name == minionName then
						instance.nameSpec = minionType .. ": " .. minionName
						instance.skillMinion, instance.skillMinionCalcs = monsterId, monsterId
						minions[#minions + 1] = { list = list, id = monsterId }
						break
					end
				end
				if not instance.skillMinion then error("Unknown " .. minionType:lower() .. ": " .. minionName) end
			end
			group.gemList[#group.gemList + 1] = instance
			hasActive = hasActive or not gem.grantedEffect.support
		end
	end
	if #group.gemList == 0 then error("Give at least one gem, one per line.") end
	for _, minion in ipairs(minions) do
		if not isValueInArray(minion.list, minion.id) then table.insert(minion.list, minion.id) end
	end
	local tab = build.skillsTab
	table.insert(tab.socketGroupList, group)
	tab.controls.groupList.selIndex = #tab.socketGroupList
	tab.controls.groupList.selValue = group
	tab:SetDisplayGroup(group)
	tab:ProcessSocketGroup(group)
	tab:AddUndoState()
	if params.makeMain then build.mainSocketGroup = #tab.socketGroupList end
	recalc()
	return commands.skills()
end

function commands.remove_socket_group(params)
	local build = requireBuild()
	local list = build.skillsTab.socketGroupList
	if not list[params.group] then
		error("No socket group " .. tostring(params.group))
	end
	table.remove(list, params.group)
	if params.group < build.mainSocketGroup then
		build.mainSocketGroup = build.mainSocketGroup - 1
	end
	build.mainSocketGroup = math.max(1, math.min(build.mainSocketGroup, #list))
	build.skillsTab:SetDisplayGroup(nil)
	build.skillsTab:AddUndoState()
	recalc()
	return commands.skills()
end

local function describeGemStats(stats, statSet, quality)
	if not data.describeStats then return {} end
	local ok, lines, map = pcall(data.describeStats, stats, statSet.statDescriptionScope, quality)
	if not ok then return {} end
	return lines, map
end

local function mappedGemStat(statSet, stat)
	if not stat then return false end
	local mapping = (statSet.statMap or {})[stat] or (data.skillStatMap or {})[stat]
	return mapping ~= nil and (type(mapping) ~= "table" or next(mapping) ~= nil)
end

-- The stat describer uses integer formatting for some effects. Comparing two
-- quality values preserves fractional rates and leaves fixed numbers in the text alone.
local function perQualityPoint(atTwenty, atForty)
	local numbers = {}
	for value in atForty:gmatch("[+-]?%d+%.?%d*") do numbers[#numbers + 1] = tonumber(value) end
	if atTwenty:gsub("[+-]?%d+%.?%d*", "#") ~= atForty:gsub("[+-]?%d+%.?%d*", "#") then
		return "One twentieth of: " .. atTwenty
	end
	local index = 0
	return (atTwenty:gsub("[+-]?%d+%.?%d*", function(value)
		index = index + 1
		local before = tonumber(value)
		local after = numbers[index]
		if before == after then return value end
		local rate = (after - before) / 20
		return string.format(value:sub(1, 1) == "+" and "%+g" or "%g", rate)
	end))
end

local function qualityDetails(effect, entries)
	local rows = {}
	for _, entry in ipairs(entries or {}) do
		local stat, value = entry[1], entry[2]
		local statSets = effect.statSets or {}
		local statSet = statSets[((entry[3] or {})[1] or 0) + 1] or statSets[1] or {}
		local twenty = describeGemStats({ [stat] = value * 20 }, statSet, true)
		local forty = describeGemStats({ [stat] = value * 40 }, statSet, true)
		local calculated = mappedGemStat(statSet, stat)
		for i, line in ipairs(twenty) do
			rows[#rows + 1] = { at20 = stripColors(line),
				per1 = stripColors(perQualityPoint(line, forty[i] or "")), calculated = calculated }
		end
		if #twenty == 0 then
			rows[#rows + 1] = { calculated = calculated, note = "PoB has no text for this quality effect." }
		end
	end
	return rows
end

local function gemEffectDetails(effect, level, raw, altActive)
	local info = grantedEffectInfo(effect, level)
	info.additionalQualityActive = altActive
	if raw then
		info.altQualityStats = plain(effect.altQualityStats)
		return info
	end
	info.id, info.levelData, info.qualityStats = nil, nil, nil
	info.quality = qualityDetails(effect, effect.qualityStats)
	info.additionalQualityAdds = qualityDetails(effect, effect.altQualityStats)
	local levelData = effect.levels and effect.levels[level]
	if levelData then
		info.requiredLevel = levelData.levelRequirement
		info.cost = plain(levelData.cost)
	else
		info.levelNote = "PoB has no level data at this level."
		info.statSets = {}
		return info
	end
	for index, statSet in ipairs(effect.statSets or {}) do
		local rawStats = info.statSets[index]
		local stats = {}
		for stat, value in pairs(rawStats.constantStats) do stats[stat] = value end
		for stat, value in pairs(rawStats.stats) do stats[stat] = value == true and 1 or value end
		if calcLib.buildSkillInstanceStats then
			local ok, resolved = pcall(calcLib.buildSkillInstanceStats, {
				level = level, quality = 0, actorLevel = levelData.levelRequirement or 1,
			}, effect, statSet, false)
			if ok then stats = resolved end
		end
		local described, map = describeGemStats(stats, statSet)
		local lines, missing = {}, {}
		local levelStats = statSet.levels and statSet.levels[level]
		if levelStats and levelStats.critChance then
			lines[#lines + 1] = string.format("%g%% critical hit chance", levelStats.critChance)
		end
		if levelStats and levelStats.baseMultiplier then
			lines[#lines + 1] = string.format("%g%% attack damage", levelStats.baseMultiplier * 100)
		end
		for _, line in ipairs(described) do
			lines[#lines + 1] = stripColors(line)
			local stat = map and map[line]
			local directCooldown = levelData.cooldown and stat and stat:find("display_cooldown", 1, true)
			if not directCooldown and not mappedGemStat(statSet, stat) then missing[#missing + 1] = stripColors(line) end
		end
		info.statSets[index] = { label = statSet.label, lines = lines, notCalculated = #missing > 0 and missing or nil }
		if effect.support and #lines == #missing then
			info.statSets[index].note = "PoB does not calculate this."
		end
	end
	return info
end

function commands.gem_info(params)
	local effect, gem, gemId = findGrantedEffect(params.name)
	local level = tonumber(params.level) or (effect.support and 1 or 20)
	local build = getBuild()
	local env = build and build.calcsTab and build.calcsTab.mainEnv
	local altActive = env and env.modDB:Flag(nil, "GemlingQuality") or false
	local info = gemEffectDetails(effect, level, params.raw, altActive)
	if effect.weaponTypes then
		info.weapons = {}
		for weapon in pairs(effect.weaponTypes) do info.weapons[#info.weapons + 1] = weapon end
		table.sort(info.weapons)
	end
	if gem then
		info.gem = { name = gem.name, tags = plain(gem.tagString or gem.tags),
			gemType = gem.gemType, tier = gem.Tier or gem.tier }
		if params.raw then info.gem.id = gemId end
		local levelData = effect.levels and effect.levels[level]
		if levelData and levelData.levelRequirement and calcLib.getGemStatRequirement then
			for _, key in ipairs({ "reqStr", "reqDex", "reqInt" }) do
				info.gem[key] = calcLib.getGemStatRequirement(levelData.levelRequirement, gem[key] or 0, effect.support)
			end
		end
		if gem.secondaryGrantedEffect then
			info.secondary = gemEffectDetails(gem.secondaryGrantedEffect, level, params.raw, altActive)
		end
	end
	return info
end

function commands.gem_search(params)
	local query = (params.query or ""):lower()
	local results = {}
	for id, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		if effect and not effect.hidden then
			local haystack = (gem.name or ""):lower() .. " " .. (effect.description or ""):lower() .. " " .. (gem.tagString or ""):lower()
			local wantSupport = params.support
			if matchesWords(haystack, query) and (wantSupport == nil or (effect.support or false) == wantSupport) then
				results[#results + 1] = { id = id, name = gem.name, support = effect.support or false, tags = gem.tagString, description = effect.description }
			end
		end
	end
	table.sort(results, function(a, b)
		if a.name ~= b.name then return a.name < b.name end
		return a.id < b.id
	end)
	local limit = tonumber(params.limit) or 50
	local trimmed = {}
	for index = 1, math.min(limit, #results) do
		trimmed[index] = results[index]
	end
	return { total = #results, results = trimmed }
end

local sideEffects

do
	local function supportTarget(name)
		local build = getBuild()
		local tab = build and build.calcsTab
		local mainSkill = tab and tab.mainEnv and tab.mainEnv.player.mainSkill
		local effect = name and findGrantedEffect(name) or mainSkill and mainSkill.activeEffect.grantedEffect
		if not effect then error("Load a build or name a skill.") end
		if mainSkill and mainSkill.activeEffect.grantedEffect == effect then
			return mainSkill, build.mainSocketGroup, nil
		end
		if mainSkill then
			for index, group in ipairs(build.skillsTab.socketGroupList) do
				if group.enabled then
					for activeIndex, skill in ipairs(group.displaySkillList or {}) do
						if skill.activeEffect.grantedEffect == effect then return skill, index, activeIndex end
					end
				end
			end
		end
		return fakeActiveSkill(effect)
	end

	local function rankSupports(build, groupIndex, skillIndex, candidates)
		local group = build.skillsTab.socketGroupList[groupIndex]
		local originalGroup, originalSkill = build.mainSocketGroup, group.mainActiveSkill
		local gems = group.gemList
		local index = #gems + 1
		local linked = {}
		for _, gem in ipairs(gems) do
			if gem.enabled and gem.gemData then linked[gem.gemData.name] = true end
		end
		local ok, rows = pcall(function()
			if skillIndex then selectMainSkill(build, groupIndex, skillIndex) end
			local calc, base = miscCalculator(build, false)
			local fast = { nodeAlloc = true, requirementsItems = true, requirementsGems = true, skipEHP = true }
			local metrics = { "CombinedDPS", "ManaCost" }
			local ranked = {}
			for _, row in ipairs(candidates) do
				local gem, gemId = findGem(row.name, false, true)
				local level = gem.naturalMaxLevel or 1
				local effect = gem.grantedEffect
				local details = gemEffectDetails(effect, level, false, false)
				local lines, missing, seen = {}, {}, {}
				local mapped = false
				for _, statSet in ipairs(details.statSets) do
					for _, line in ipairs(statSet.lines) do
						line = line:gsub("%s+", " ")
						if not seen[line] then lines[#lines + 1], seen[line] = line, true end
					end
					for _, line in ipairs(statSet.notCalculated or {}) do missing[#missing + 1] = line:gsub("%s+", " ") end
					mapped = mapped or #statSet.lines > #(statSet.notCalculated or {})
				end
				row.effects = #lines > 0 and lines or { (stripColors(effect.description) or "PoB has no effect text."):gsub("%s+", " ") }
				local output = base
				if linked[row.name] then
					row.note = "Already linked."
				else
					local instance = gemInstance({ level = level }, gem, gemId)
					instance.gemData, instance.skillId = gem, gem.grantedEffectId
					gems[index] = instance
					output = calc({}, false, fast)
					gems[index] = nil
				end
				local deltas = metricDeltas(base, output, metrics)
				row.manaCost = deltas.ManaCost
				row.sideEffects = sideEffects(base, output)
				local beforeCooldown, afterCooldown = base.Cooldown or 0, output.Cooldown or 0
				local beforeSpeed, afterSpeed = base.Speed or 0, output.Speed or 0
				local beforeDps, afterDps = deltas.CombinedDPS.before, deltas.CombinedDPS.after
				local slowerGain = afterDps > beforeDps and afterSpeed < beforeSpeed
					and afterDps * afterSpeed < beforeDps * beforeSpeed
				if afterCooldown > beforeCooldown and (slowerGain
					or (afterSpeed >= beforeSpeed and afterCooldown * afterSpeed > 1)) then
					row.note = "PoB's DPS can ignore the longer cooldown. Compare damage per use and cooldown."
					row.pobDps = deltas.CombinedDPS
				elseif not mapped then
					row.note = "PoB does not calculate this."
				else
					row.gain = deltas.CombinedDPS
				end
				row.notCalculated = #missing > 0 and missing or nil
				ranked[#ranked + 1] = row
			end
			table.sort(ranked, function(a, b)
				if (a.gain ~= nil) ~= (b.gain ~= nil) then return a.gain ~= nil end
				if a.gain and a.gain.delta ~= b.gain.delta then return a.gain.delta > b.gain.delta end
				return a.name < b.name
			end)
			return ranked
		end)
		gems[index], build.mainSocketGroup, group.mainActiveSkill = nil, originalGroup, originalSkill
		recalc()
		if not ok then error(rows, 0) end
		return rows
	end

	function commands.support_options(params)
		local skill, group, activeIndex = supportTarget(params.name)
		local effect = skill.activeEffect.grantedEffect
		if params.candidates and group then
			return { skill = effect.name, group = group, results = rankSupports(requireBuild(), group, activeIndex, params.candidates) }
		end
		local seen, results = {}, {}
		for _, gem in pairs(data.gems) do
			local support = gem.grantedEffect
			if support and support.support and not support.hidden and not seen[gem.name] then
				seen[gem.name] = true
				local ok, compatible = pcall(calcLib.canGrantedEffectSupportActiveSkill, support, skill)
				if ok and compatible then
					results[#results + 1] = { name = gem.name, family = gem.gemFamily or gem.name,
						tier = gem.Tier or gem.tier, lineage = gem.tags and gem.tags.lineage or false,
						gameId = gem.gameId }
				end
			end
		end
		return { skill = effect.name, group = group, supports = results }
	end
end

-- Passive tree ----------------------------------------------------------------

-- Skill properties whose change can matter even when PoB's DPS ignores it (a shorter storm, a
-- smaller area, slower movement). Changes over 5% are reported next to every tree move.
local SIDE_EFFECT_KEYS = {
	"Duration", "AreaOfEffectRadius", "AreaOfEffectRadiusMetres", "ProjectileCount", "ProjectileSpeedMod",
	"ChainMax", "PierceCount", "Cooldown", "Speed", "ManaCost", "LifeCost", "CritChance", "HitChance",
	"ManaRegenRecovery", "ManaLeechGainRate", "NetManaRegen",
	"EffectiveMovementSpeedMod", "Life", "EnergyShield", "Mana", "Spirit", "TotalEHP",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
}

sideEffects = function(base, output)
	local effects = {}
	for _, key in ipairs(SIDE_EFFECT_KEYS) do
		local before, after = tonumber((metricValue(base, key))), tonumber((metricValue(output, key)))
		if key == "Cooldown" then before, after = before or 0, after or 0 end
		if before and after and math.abs(after - before) > math.max(math.abs(before) * 0.05, 1e-6) then
			effects[key] = { before = plain(before), after = plain(after) }
		end
	end
	return effects
end

function commands.tree_allocated(params)
	local build = requireBuild()
	local spec = build.spec
	local nodes = {}
	for _, node in pairs(spec.allocNodes) do
		if not params.notablesOnly or node.type == "Notable" or node.type == "Keystone" then
			nodes[#nodes + 1] = nodeInfo(spec, node, true)
		end
	end
	table.sort(nodes, function(a, b) return a.id < b.id end)
	return { class = spec.curClassName, ascendancy = spec.curAscendClassName, nodes = nodes }
end

local function detailedNodeInfo(spec, node)
	local info = nodeInfo(spec, node, true)
	info.connections = {}
	local seen = {}
	for _, other in ipairs(node.linked or {}) do
		if not seen[other.id] then
			seen[other.id] = true
			info.connections[#info.connections + 1] = nodeRef(other)
		end
	end
	table.sort(info.connections, function(a, b) return a.id < b.id end)

	local original = spec.tree.nodes[node.id] or node
	if node.isAttribute then
		info.attributeChoices = {}
		for _, option in ipairs(original.options or {}) do
			info.attributeChoices[#info.attributeChoices + 1] = { name = option.name, stats = plain(option.stats) }
		end
	elseif original.isSwitchable and original.options then
		local active = original.options[spec.curClassName] or original.options[spec.curAscendClassName]
		info.isSwitchable = true
		if active then
			info.classVariant = { name = active.name or original.name, stats = plain(active.stats or original.stats),
				class = spec.curClassName, ascendancy = active.ascendancyName }
		end
	end
	if node.isJewelSocket or node.containJewelSocket then
		local radii = {}
		if not node.noRadius and not node.containJewelSocket then
			for _, radius in ipairs(data.jewelRadius or {}) do
				radii[#radii + 1] = { label = radius.label, inner = math.sqrt(radius.innerSquared),
					outer = math.sqrt(radius.outerSquared) }
			end
		end
		info.jewelSocket = { sinister = node.sinister or false,
			noRadius = node.noRadius or node.containJewelSocket or false, radii = radii }
	end
	if node.recipe then info.recipe = plain(node.recipe) end
	if node.isMultipleChoice then info.isMultipleChoice = true end
	if node.isMultipleChoiceOption then info.isMultipleChoiceOption = true end
	if node.isFreeAllocate then info.isFreeAllocate = true end
	if node.unlockConstraint then
		local required = {}
		for _, id in ipairs(node.unlockConstraint.nodes or {}) do
			local prerequisite = spec.nodes[id]
			required[#required + 1] = prerequisite and nodeRef(prerequisite) or { id = id }
		end
		info.unlockConstraint = { ascendancy = node.unlockConstraint.ascendancy, nodes = required,
			met = unlockReason(spec, node) == nil }
	end
	return info
end

local function passiveTypes(spec, requested)
	local types, valid, selected = {}, {}, {}
	for _, node in pairs(spec.nodes) do
		if node.type and not types[node.type:lower()] then
			types[node.type:lower()] = node.type
			valid[#valid + 1] = node.type
		end
	end
	for _, kind in ipairs(requested) do
		local canonical = types[kind:lower()]
		if not canonical then
			table.sort(valid)
			error("Unknown passive node type: " .. kind .. ". Valid types: " .. table.concat(valid, ", "))
		end
		selected[canonical] = true
	end
	return selected
end

function commands.tree_search(params)
	local build = requireBuild()
	local spec = build.spec
	local query = (params.query or ""):lower()
	local results = {}
	local types = passiveTypes(spec, { params.type })
	for _, node in pairs(spec.nodes) do
		if node.dn and ownAscendancy(spec, node.ascendancyName) and node.type ~= "ClassStart" and node.type ~= "AscendClassStart" then
			local text = node.dn:lower() .. "\n" .. table.concat(node.sd or {}, "\n"):lower()
			if matchesWords(text, query) and (not next(types) or types[node.type]) then
				results[#results + 1] = nodeInfo(spec, node, true)
			end
		end
	end
	table.sort(results, function(a, b)
		if a.allocated ~= b.allocated then
			return a.allocated
		end
		local aCost, bCost = a.pathCost or math.huge, b.pathCost or math.huge
		if aCost ~= bCost then return aCost < bCost end
		return a.id < b.id
	end)
	local limit = tonumber(params.limit) or 20
	local trimmed = {}
	for index = 1, math.min(limit, #results) do
		local hit = results[index]
		local node = spec.nodes[hit.id]
		if node.unlockConstraint then
			local names = {}
			for _, id in ipairs(node.unlockConstraint.nodes or {}) do
				local prerequisite = spec.nodes[id]
				names[#names + 1] = prerequisite and prerequisite.dn or tostring(id)
			end
			local prefix = not unlockReason(spec, node) and "Unlocked by " or "Requires "
			local ascendancy = node.unlockConstraint.ascendancy
			hit.unlock = prefix .. (ascendancy and (ascendancy .. ": ") or "") .. table.concat(names, ", ")
		end
		trimmed[index] = hit
	end
	return { total = #results, results = trimmed, treeVersion = spec.treeVersion }
end

local ATTRIBUTE_INDEX = { Str = 1, Dex = 2, Int = 3 }

local function attributeIndex(spec, name)
	if name and not ATTRIBUTE_INDEX[name] then error("Attribute must be Str, Dex or Int.") end
	if name and not spec.SwitchAttributeNode then error("This PoB version cannot switch attribute passives.") end
	return ATTRIBUTE_INDEX[name] or spec.attributeIndex or 1
end

local function pathOverride(spec, path, index, cache)
	local add, remove = {}, {}
	for _, node in ipairs(path) do
		if not spec.allocNodes[node.id] then
			local simulated = node
			if node.isAttribute and spec.SwitchAttributeNode then
				if not cache[node.id] then
					local saved = spec.hashOverrides[node.id]
					spec:SwitchAttributeNode(node.id, index)
					cache[node.id] = setmetatable(spec.hashOverrides[node.id], { __index = node })
					spec.hashOverrides[node.id] = saved
				end
				simulated = cache[node.id]
			end
			add[simulated] = true
			if node.isMultipleChoiceOption then
				for _, parent in ipairs(node.linked) do
					if parent.isMultipleChoice then
						for _, sibling in ipairs(parent.linked) do
							if sibling ~= node and sibling.isMultipleChoiceOption and sibling.alloc then
								remove[sibling] = true
							end
						end
					end
				end
			end
		end
	end
	return { addNodes = add, removeNodes = next(remove) and remove or nil }
end

local function passiveUndo(spec)
	local undo = spec:CreateUndoState()
	undo.secondaryAscendClassId = spec.curSecondaryAscendClassId
	return undo
end

local function restorePassiveSpec(spec, undo)
	spec:RestoreUndoState(undo)
	spec:BuildAllDependsAndPaths()
	recalc()
end

local function allocatePassive(spec, node, index, validatedPath)
	local path, _, reason = passiveRoute(spec, node)
	if not path then return reason end
	path = validatedPath or path
	if node.alloc then return nil end
	local saved = spec.attributeIndex
	spec.attributeIndex = index
	-- PoB versions require a cached path even when an effect opens this node directly.
	local originalPath = node.path
	if not originalPath then node.path = path end
	local ok, err = pcall(spec.AllocNode, spec, node, path)
	spec.attributeIndex = saved
	if not ok then
		node.path = originalPath
		error(err, 0)
	end
end

local function ascendancyNodes(tree, class, ascendancy)
	local start = tree.nodes[ascendancy.startNodeId]
	if not start then return {} end
	local nodes = {}
	for id, node in pairs(tree.nodes) do
		if node.ascendancyName == start.ascendancyName then
			local options = node.isSwitchable and node.options or {}
			nodes[id] = options[class.name] or options[ascendancy.name] or node
		end
	end

	local distance, queue = { [start.id] = 0 }, { start.id }
	local index = 1
	while queue[index] do
		local id = queue[index]
		for _, link in ipairs(nodes[id].linkedId or {}) do
			if nodes[link] and not distance[link] then
				distance[link] = distance[id] + 1
				queue[#queue + 1] = link
			end
		end
		index = index + 1
	end

	local rows = {}
	for id, node in pairs(nodes) do
		if node.type == "Notable" or node.type == "Normal" or node.type == "Keystone" then
			-- PoB changes a variant's text and mods but keeps the graph ID.
			local row = { id = id, name = node.dn }
			row.type, row.stats, row.points = node.type, plain(node.sd), nodePointCost(node)
			row.notCalculated, row.grantedSkills, row.configuration = passiveDetails(node)

			local via, choices = {}, {}
			for _, link in ipairs(node.linkedId or {}) do
				local other = nodes[link]
				if other and not isStartNode(other) then
					if node.isMultipleChoice and other.isMultipleChoiceOption then
						choices[#choices + 1] = { id = link, name = other.dn }
					elseif (node.isMultipleChoiceOption and other.isMultipleChoice)
						or (distance[id] and distance[link] == distance[id] - 1) then
						via[#via + 1] = { id = link, name = other.dn }
					end
				end
			end
			row.via = #via > 0 and via or nil
			row.choices = #choices > 0 and choices or nil
			row.isChoice = node.isMultipleChoiceOption or nil
			if node.unlockConstraint then
				local unlock = { ascendancy = node.unlockConstraint.ascendancy, nodes = {} }
				for _, required in ipairs(node.unlockConstraint.nodes or {}) do
					local prerequisite = nodes[required] or tree.nodes[required]
					if prerequisite then unlock.nodes[#unlock.nodes + 1] = { id = required, name = prerequisite.dn } end
				end
				row.unlock = unlock
			end
			rows[#rows + 1] = row
		end
	end
	table.sort(rows, function(a, b)
		if a.type ~= b.type then return a.type < b.type end
		if a.name ~= b.name then return a.name < b.name end
		return a.id < b.id
	end)
	return rows
end

function commands.ascendancies(params)
	local build = getBuild()
	local tree = build and build.spec and build.spec.tree or main:LoadTree(latestTreeVersion)
	local classFilter = params.className and params.className:lower()
	local nameFilter = params.name and params.name:lower()
	local classes, classNames, namesByPrefix = {}, {}, {}
	for _, class in pairs(tree.classes) do
		classNames[#classNames + 1] = class.name
		if not classFilter or class.name:lower() == classFilter then
			local names = {}
			for _, ascendancy in pairs(class.classes or class.ascendancies) do
				if ascendancy.startNodeId then
					if nameFilter and (ascendancy.name:lower() == nameFilter
						or (ascendancy.id and tostring(ascendancy.id):lower() == nameFilter)) then
						return { class = class.name, name = ascendancy.name, treeVersion = tree.treeVersion,
							nodes = ascendancyNodes(tree, class, ascendancy) }
					end
					names[#names + 1] = ascendancy.name
					if nameFilter and #nameFilter >= 3 and ascendancy.name:lower():find(nameFilter:sub(1, 3), 1, true) then
						namesByPrefix[#namesByPrefix + 1] = ascendancy.name
					end
				end
			end
			table.sort(names)
			classes[#classes + 1] = { name = class.name, ascendancies = names }
		end
	end
	if #classes == 0 then
		table.sort(classNames)
		error("Unknown class: " .. tostring(params.className) .. ". Classes: " .. table.concat(classNames, ", "))
	end
	if nameFilter then
		table.sort(namesByPrefix)
		local hint = #namesByPrefix > 0 and " Nearby names: " .. table.concat(namesByPrefix, ", ")
			or " Use ascendancies without a name to list valid choices."
		error("Unknown ascendancy: " .. tostring(params.name) .. "." .. hint)
	end
	table.sort(classes, function(a, b) return a.name < b.name end)
	return { classes = classes, treeVersion = tree.treeVersion }
end

function commands.tree_growth_input()
	local spec = requireBuild().spec
	local nodes = {}
	local primary, secondary = ascendancyNames(spec)
	for _, node in pairs(spec.nodes) do
		if node.type ~= "OnlyImage" then
			local path, _, reason = passiveRoute(spec, node)
			local links, providers = {}, {}
			for _, provider in ipairs(node.intuitiveLeapLikesAffecting or {}) do
				providers[#providers + 1] = provider.id
			end
			for _, other in ipairs(node.linked or {}) do
				links[#links + 1] = other.id
			end
			nodes[#nodes + 1] = {
				id = node.id, name = node.dn, gameId = node.stringId, type = node.type,
				mode = spec.allocNodes[node.id] and (node.allocMode or 0),
				ascendancy = node.ascendancyName, links = links, unlock = node.unlockConstraint,
				free = nodePointCost(node) == 0, leapProviders = providers,
				reachable = path ~= nil, reason = reason,
				choice = node.isMultipleChoiceOption, choiceParent = node.isMultipleChoice,
			}
		end
	end
	return { nodes = nodes, class = spec.curClassName, ascendancy = primary,
		secondaryAscendancy = secondary, ascendancyDisplayName = spec.curAscendClassName,
		secondaryAscendancyDisplayName = spec.curSecondaryAscendClassName }
end

-- Cache the item setup only when PoB's item database holds the exact anoint
-- modifier. If a version copies or transforms it, use the regular calculator.
local function anointCalculator(build, override, mod, fast)
	local engine = build.calcsTab.calcs
	if not (engine and engine.initEnv and engine.perform) then return nil end
	local env, player, enemy, minion = engine.initEnv(build, "CALCULATOR", override)
	local mods = env.itemModDB and env.itemModDB.mods
	for _, stored in ipairs(mods and mods.GrantedPassive or {}) do
		if stored == mod then
			local cache = { cachedPlayerDB = player, cachedEnemyDB = enemy, cachedMinionDB = minion,
				env = env, accelerate = { requirementsItems = true, requirementsGems = fast.requirementsGems } }
			return function()
				cache.env = engine.initEnv(build, "CALCULATOR", override, cache)
				cache.env.override = override
				engine.perform(cache.env, fast.skipEHP)
				return cache.env.player.output
			end
		end
	end
end

local function suggestAnoints(build, params, calc, base, metrics, full)
	local spec, tab = build.spec, build.itemsTab
	local slot = tab.slots.Amulet
	local equipped = slot and tab.items[slot.selItemId]
	local display, enchantSlot = tab.displayItem, tab.anointEnchantSlot
	if equipped and not tab.anointItem then error("This PoB version cannot preview amulet anoints.") end
	local results = {}
	local primary = metrics[1]
	local fast = { skipEHP = MINION_METRICS[primary] or full, fullDPSOnly = full,
		requirementsGems = MINION_METRICS[primary] or full }
	local previewItem, anointMod, rankAnoint, withoutAnoint
	local function preview(original, options)
		if equipped then
			if options and spec.allocNodes[original.id] then
				-- Allocating a notable twice contributes only the loss of the
				-- anoint it replaces. This baseline is shared by all such rows.
				if not withoutAnoint then
					withoutAnoint = calc({ repSlotName = slot.slotName, repItem = tab:anointItem(nil) }, full)
				end
				return withoutAnoint
			end
			local item
			if options and not previewItem then
				previewItem = tab:anointItem(original)
				-- PoB resolves the anoint from this modifier. Keep the rest of
				-- the parsed amulet, including any second anoint, for the ranking pass.
				for _, mod in ipairs(previewItem.modList or {}) do
					if mod.name == "GrantedPassive" and type(mod.value) == "string"
						and mod.value:lower() == original.dn:lower() then
						if anointMod then anointMod = nil; break end
						anointMod = mod
					end
				end
				if anointMod and not full then
					rankAnoint = anointCalculator(build, { repSlotName = slot.slotName, repItem = previewItem }, anointMod, fast)
				end
			end
			if options and anointMod then
				anointMod.value = original.dn:lower()
				if rankAnoint then return rankAnoint() end
				item = previewItem
			else
				item = tab:anointItem(original)
			end
			return calc({ repSlotName = slot.slotName, repItem = item }, full, options)
		end
		if spec.allocNodes[original.id] then return base end
		return calc({ addNodes = { [spec.nodes[original.id] or original] = true } }, full, options)
	end
	local prices, budget, query = params.emotionPrices, tonumber(params.maxDivine), params.query and params.query:lower()
	local function recipePrice(node)
		local sum = 0
		for _, emotion in ipairs(node.recipe) do
			local price = prices and tonumber(prices[emotion])
			if not price then return nil end
			sum = sum + price
		end
		return sum
	end
	local total
	local overBudget, unpriced = 0, 0
	local cheaper = {}
	local ok, err = pcall(function()
		tab.displayItem, tab.anointEnchantSlot = equipped, 1
		for _, original in pairs(spec.tree.nodes) do
			if original.type == "Notable" and #(original.recipe or {}) > 0
				and (not query or (original.dn .. "\n" .. table.concat(original.sd or {}, "\n")):lower():find(query, 1, true)) then
				local price = recipePrice(original)
				if budget and not price then
					unpriced = unpriced + 1
				elseif budget and price > budget then
					overBudget = overBudget + 1
				else
					local gain = metricNumber(preview(original, fast), primary) - metricNumber(base, primary)
					results[#results + 1] = { node = original, score = gain, divine = price }
				end
			end
		end
		table.sort(results, function(a, b)
			if a.score ~= b.score then return a.score > b.score end
			if a.divine ~= b.divine then return (a.divine or math.huge) < (b.divine or math.huge) end
			return a.node.id < b.node.id
		end)
		total = #results
		-- The best gain at each price: every row costs less than all rows above it.
		local lowest = math.huge
		for _, row in ipairs(results) do
			if row.score <= 0 then break end
			if row.divine and row.divine < lowest then
				lowest = row.divine
				cheaper[#cheaper + 1] = { node = nodeRef(row.node), divine = row.divine, gain = row.score }
			end
		end
		for i = total, math.max(0, tonumber(params.limit) or 15) + 1, -1 do results[i] = nil end
		for _, row in ipairs(results) do
			local node = row.node
			row.deltas = metricDeltas(base, preview(node), metrics)
			row.node, row.recipe, row.stats = nodeRef(node), plain(node.recipe), plain(node.sd)
			row.alreadyAllocated = spec.allocNodes[node.id] and true or nil
			row.notCalculated, row.grantedSkills, row.configuration = passiveDetails(node)
		end
	end)
	tab.displayItem, tab.anointEnchantSlot = display, enchantSlot
	if not ok then error(err, 0) end
	return { source = "anoint", metric = primary, evaluated = total, base = pick(base, metrics),
		bestByPrice = #cheaper > 0 and cheaper or nil,
		overBudget = budget and overBudget or nil, unpriced = budget and unpriced or nil,
		damageSource = select(2, metricValue(base, primary)), results = results,
		note = equipped and "Replaces the first anoint on the equipped amulet." or "No amulet equipped. Values each notable by itself." }
end

function commands.tree_suggest(params)
	local build = requireBuild()
	local spec = build.spec
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life" }
	local primary = metrics[1]
	local maxCost = tonumber(params.maxCost) or 3
	local useFullDPS = not not isValueInArray(metrics, "FullDPS")
	local calcFunc, base = miscCalculator(build, useFullDPS)
	if params.source == "anoint" then return suggestAnoints(build, params, calcFunc, base, metrics, useFullDPS) end
	local typeFilter = passiveTypes(spec, params.types or {})
	local index, attributes = attributeIndex(spec, params.attribute), {}
	local results = {}
	local evaluated = 0
	for _, node in pairs(spec.nodes) do
		if not node.alloc and not isStartNode(node) and node.type ~= "Mastery"
			and (not node.ascendancyName or params.includeAscendancy)
			and (not next(typeFilter) or typeFilter[node.type]) then
			local path, cost = passiveRoute(spec, node)
			if path and cost <= maxCost then
				local override = pathOverride(spec, path, index, attributes)
				local ok, output = pcall(calcFunc, override, useFullDPS)
				evaluated = evaluated + 1
				if ok then
					local deltas = metricDeltas(base, output, metrics)
					results[#results + 1] = {
						node = node,
						cost = cost,
						path = path,
						deltas = deltas,
						sideEffects = sideEffects(base, output),
						score = deltas[primary].delta / math.max(1, cost),
					}
				end
			end
		end
	end
	table.sort(results, function(a, b)
		if a.score ~= b.score then return a.score > b.score end
		return a.node.id < b.node.id
	end)
	local limit = tonumber(params.limit) or 15
	local trimmed = {}
	for position = 1, math.min(limit, #results) do
		local row = results[position]
		row.notCalculated = passiveDetails(row.node)
		row.node = nodeInfo(spec, row.node, true)
		local names = {}
		for i = #row.path, 1, -1 do names[#names + 1] = row.path[i].dn end
		row.path = names
		trimmed[position] = row
	end
	return { metric = primary, evaluated = evaluated, base = pick(base, metrics),
		damageSource = select(2, metricValue(base, primary)), results = trimmed }
end
-- One node in detail: stats, neighbours and the notables and keystones within a few steps.
function commands.tree_node(params)
	local build = requireBuild()
	local spec = build.spec
	local node = findNode(spec, params.node)
	local info = detailedNodeInfo(spec, node)
	info.treeVersion = spec.treeVersion
	info.reminder = plain(node.reminderText)
	info.flavour = plain(node.flavourText)
	local path = passiveRoute(spec, node)
	if path then info.pathFromTree = pathRefs(path) end
	if spec.allocNodes[node.id] and node.depends then
		info.removingAlsoRemoves = {}
		for _, dependent in ipairs(node.depends) do
			if dependent ~= node and dependent.alloc then
				info.removingAlsoRemoves[#info.removingAlsoRemoves + 1] = { id = dependent.id, name = dependent.dn }
			end
		end
	end
	info.neighbours = {}
	for _, other in ipairs(node.linked or {}) do
		if other.type ~= "ClassStart" and other.type ~= "AscendClassStart" then
			info.neighbours[#info.neighbours + 1] = nodeInfo(spec, other, false)
		end
	end
	-- Breadth-first walk over the tree graph for nearby notables and keystones.
	local radius = tonumber(params.radius) or 4
	local seen, frontier, nearby = { [node] = 0 }, { node }, {}
	for step = 1, radius do
		local nextFrontier = {}
		for _, current in ipairs(frontier) do
			for _, other in ipairs(current.linked or {}) do
				local sameArea = (other.ascendancyName == node.ascendancyName)
				if seen[other] == nil and sameArea and other.type ~= "ClassStart" and other.type ~= "AscendClassStart" then
					seen[other] = step
					nextFrontier[#nextFrontier + 1] = other
					if other.type == "Notable" or other.type == "Keystone" or other.type == "Socket" then
						local entry = nodeInfo(spec, other, true)
						entry.stepsFromHere = step
						nearby[#nearby + 1] = entry
					end
				end
			end
		end
		frontier = nextFrontier
	end
	table.sort(nearby, function(a, b) return a.stepsFromHere < b.stepsFromHere end)
	info.nearby = nearby
	return info
end

function commands.tree_path(params)
	local spec = requireBuild().spec
	local target = findNode(spec, params.to)
	local source = params.from and findNode(spec, params.from)
	local result = { to = nodeRef(target), reachable = false }
	if source then result.from = nodeRef(source) end
	local path, cost, reason = passiveRoute(spec, target)
	if not source then
		result.reachable, result.cost, result.reason = path ~= nil, cost, reason
		if path then result.path = pathRefs(path) end
		return result
	end

	local _, _, sourceReason = passiveRoute(spec, source, true)
	if sourceReason and (not ownAscendancy(spec, source.ascendancyName) or unlockReason(spec, source)) then
		result.reason = sourceReason
		return result
	end
	if source == target and ownAscendancy(spec, target.ascendancyName) and not unlockReason(spec, target) then
		local allocated = spec.allocNodes[target.id] ~= nil
		result.reachable, result.cost, result.path = true, allocated and 0 or nodePointCost(target),
			allocated and {} or { nodeRef(target) }
		return result
	end
	if #(source.intuitiveLeapLikesAffecting or {}) > 0 and source.alloc and not source.connectedToStart then
		result.reason = "This passive is allocated without a connection to a start."
		return result
	end

	-- PoB's path finder writes three fields per node. Use fresh path tables so it
	-- cannot wipe the cached paths that belong to the actual allocated tree.
	local saved = {}
	for _, node in pairs(spec.nodes) do
		saved[#saved + 1] = { node, node.path, node.pathDist, node.pathRoot }
		node.path, node.pathDist, node.pathRoot = nil, nil, nil
	end
	local ok, err = pcall(spec.BuildNodePathsToRootNodes, spec, { source })
	if ok then
		path, cost, reason = passiveRoute(spec, target, true)
		result.reachable, result.cost, result.reason = path ~= nil, cost, reason
		if path then result.path = pathRefs(path) end
	end
	for _, entry in ipairs(saved) do
		local node = entry[1]
		node.path, node.pathDist, node.pathRoot = entry[2], entry[3], entry[4]
	end
	if not ok then error(err) end
	return result
end



-- Resource keys the sustain analysis reads. Spend is the main skill's cost at PoB's cast rate.
local SUSTAIN_KEYS = {
	"Speed", "ManaCost", "ManaPerSecondCost", "ManaUnreserved", "ManaCostPayablePool", "Mana",
	"ManaRegenRecovery", "NetManaRegen", "ManaLeechGainRate", "ManaRecoupRecoveryAvg",
	"LifeCost", "LifePerSecondCost", "LifeUnreserved", "Life", "LifeRegenRecovery", "NetLifeRegen",
	"LifeLeechGainRate", "LifeRecoupRecoveryAvg",
	"ESCost", "ESPerSecondCost", "EnergyShield", "EnergyShieldRegenRecovery", "NetEnergyShieldRegen",
	"EnergyShieldLeechGainRate", "EnergyShieldRecoupRecoveryAvg", "EnergyShieldRecharge",
	"EnergyShieldProtectsMana", "CombinedDPS", "TotalEHP",
}

-- Raw numbers for the sustain analysis: the build as configured, plus the same numbers with
-- Arcane Surge flipped and with each enabled buff or condition turned off, so the caller can see
-- which configuration assumptions the sustain depends on.
function commands.sustain_raw(params)
	local build = requireBuild()
	local configTab = build.configTab
	local function snapshot()
		local output = build.calcsTab.mainOutput
		local values = pick(output, SUSTAIN_KEYS)
		values.Speed = plain(output.Speed)
		values.costWarnings = costWarnings(output)
		return values
	end
	local function withConfig(var, value)
		local saved = configTab.input[var]
		configTab.input[var] = value
		configTab:BuildModList()
		recalc()
		local values = snapshot()
		configTab.input[var] = saved
		configTab:BuildModList()
		recalc()
		return values
	end
	local result = { base = snapshot(), skill = describeMainSkill(build), scenarios = {} }
	if result.skill and result.skill.triggerWarning then return result end
	local surge = configTab.input.buffArcaneSurge and true or false
	result.arcaneSurgeConfigured = surge
	result.scenarios[#result.scenarios + 1] = {
		var = "buffArcaneSurge",
		label = surge and "without Arcane Surge" or "with Arcane Surge",
		values = withConfig("buffArcaneSurge", not surge),
	}
	if params.scanConfig ~= false then
		for _, option in ipairs(getConfigOptions()) do
			local current = option.var and configTab.input[option.var]
			if option.type == "check" and current == true and option.var ~= "buffArcaneSurge" then
				result.scenarios[#result.scenarios + 1] = {
					var = option.var,
					label = "without: " .. stripColors(option.label or option.var),
					values = withConfig(option.var, false),
				}
			end
		end
	end

	-- Mechanics driven by mana spent: the Arcane Surge support and Sigil of Power.
	local env = build.calcsTab.mainEnv
	local mainSkill = env.player.mainSkill
	if mainSkill then
		for _, other in ipairs(mainSkill.effectList or {}) do
			local granted = other.grantedEffect
			if granted and granted.id == "SupportArcaneSurgePlayer" then
				local stats = {}
				for _, pair in ipairs(granted.statSets[1].constantStats or {}) do stats[pair[1]] = pair[2] end
				local durationMod = 1
				local okMod, mod = pcall(calcLib.mod, mainSkill.skillModList, mainSkill.skillCfg, "Duration")
				if okMod and type(mod) == "number" then durationMod = mod end
				result.arcaneSurgeSupport = {
					duration = (stats.support_arcane_surge_base_duration_ms or 10000) / 1000 * durationMod,
					thresholdPctOfMaxMana = stats["support_arcane_surge_gain_buff_on_%_of_maximum_mana_use_threshold"] or 100,
				}
			end
		end
	end
	for _, active in ipairs(env.player.activeSkillList or {}) do
		local granted = active.activeEffect and active.activeEffect.grantedEffect
		if granted and granted.name == "Sigil of Power" then
			local stats = {}
			for _, pair in ipairs(granted.statSets[1].constantStats or {}) do stats[pair[1]] = pair[2] end
			local okDuration, duration = pcall(calcSkillDuration, active.skillModList, active.skillCfg, active.skillData, env, env.enemyDB)
			if not okDuration or type(duration) ~= "number" or duration <= 0 then
				duration = active.skillData.duration
			end
			local maxStages = env.player.modDB:Sum("BASE", nil, "Multiplier:SigilOfPowerMaxStages")
			if not maxStages or maxStages <= 0 then
				maxStages = stats.circle_of_power_max_stages or 4
			end
			local byStage = {}
			for stage = 0, maxStages do
				local values = withConfig("sigilOfPowerStages", stage)
				byStage[#byStage + 1] = { stage = stage, CombinedDPS = values.CombinedDPS }
			end
			result.sigilOfPower = {
				duration = duration,
				cooldown = active.skillData.cooldown or (granted.levels[active.activeEffect.level] or {}).cooldown,
				maxStages = maxStages,
				manaPctPerStage = stats["base_circle_of_power_mana_%_spend_per_upgrade"] or 50,
				configuredStages = configTab.input.sigilOfPowerStages,
				dpsByStage = byStage,
			}
			break
		end
	end
	return result
end

-- What removing this allocated node would take away: the node and everything only connected
-- through it. Returns nil when the removal is not a plain regular-tree respec.
local function socketHoldsJewel(build, node)
	local socket = build.itemsTab.sockets and build.itemsTab.sockets[node.id]
	return socket ~= nil and socket.selItemId ~= nil and socket.selItemId ~= 0
end

local function removalUnit(build, node, maxFreed)
	if isStartNode(node) or node.ascendancyName or node.isMultipleChoice or node.isMultipleChoiceOption then
		return nil
	end
	local set, ids, freed = {}, {}, 0
	for _, dependent in ipairs(node.depends or { node }) do
		if dependent.alloc and (isStartNode(dependent) or dependent.ascendancyName
			or dependent.isMultipleChoiceOption or (dependent.allocMode and dependent.allocMode ~= 0)) then
			return nil
		end
		if dependent.alloc then
			-- This calculation does not remove the jewel in an allocated socket.
			if socketHoldsJewel(build, dependent) then return nil end
			set[dependent] = true
			ids[#ids + 1] = dependent.id
			freed = freed + nodePointCost(dependent)
		end
	end
	if freed == 0 or freed > maxFreed then
		return nil
	end
	table.sort(ids)
	return { root = node, set = set, freed = freed, key = table.concat(ids, ",") }
end

local function unionUnits(a, b)
	local set, freed = {}, 0
	for node in pairs(a.set) do set[node] = true; freed = freed + 1 end
	for node in pairs(b.set) do
		if not set[node] then set[node] = true; freed = freed + 1 end
	end
	return { roots = { a.root, b.root }, set = set, freed = freed }
end

local function nodeNames(set)
	local names = {}
	for node in pairs(set) do
		names[#names + 1] = node.dn
	end
	table.sort(names)
	return names
end

-- True when the addition path still touches the tree after the removal.
local function pathStaysConnected(spec, addition, removeSet)
	local target = addition.node
	local providers = target.intuitiveLeapLikesAffecting or {}
	for _, provider in ipairs(providers) do
		if not removeSet[provider] then return true end
	end
	if #providers > 0 then return false end
	for _, pathNode in ipairs(addition.path) do
		for _, other in ipairs(pathNode.linked or {}) do
			if spec.allocNodes[other.id] and not removeSet[other]
				and (#(other.intuitiveLeapLikesAffecting or {}) == 0 or other.connectedToStart) then
				return true
			end
		end
	end
	return false
end

-- Local search for a better tree with the same number of points: repeatedly take the best swap of
-- a small removable branch for a reachable path, as long as guarded metrics do not drop.
function commands.tree_optimize(params)
	local build = requireBuild()
	local spec = build.spec
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life" }
	local primary = metrics[1]
	local useFullDPS = primary == "FullDPS"
	local maxLossPct = tonumber(params.maxLossPct) or 0
	local maxSteps = tonumber(params.maxSteps) or 6
	local maxRespec = tonumber(params.maxRespec) or 12
	local maxFreed = tonumber(params.maxRemove) or 4
	local maxCost = tonumber(params.maxCost) or 5
	local removalPool = tonumber(params.removalPool) or 12
	local additionPool = tonumber(params.additionPool) or 20
	local minGainPct = tonumber(params.minGainPct) or 0.1

	local undo = passiveUndo(spec)
	local index = attributeIndex(spec, params.attribute)
	local originalAlloc = {}
	for id, node in pairs(spec.allocNodes) do
		originalAlloc[id] = node
	end
	local _, original = miscCalculator(build, useFullDPS)
	local reportKeys = { primary }
	for index = 2, #metrics do reportKeys[#reportKeys + 1] = metrics[index] end
	for _, key in ipairs({ "Str", "Dex", "Int" }) do reportKeys[#reportKeys + 1] = key end

	local guardSustain = params.guardSustain ~= false
	local originalMargins = resourceMargins(original)
	local originalWarnings = costWarnings(original)
	local function acceptable(output)
		if guardSustain then
			-- No new "not enough <resource>" warnings, and no resource drains faster than before.
			for key in pairs(costWarnings(output)) do
				if not originalWarnings[key] then
					return false
				end
			end
			for resource, margin in pairs(resourceMargins(output)) do
				local before = originalMargins[resource]
				if margin < math.min(before, 0) - 1e-6 then
					return false
				end
			end
		end
		for index = 2, #metrics do
			local key = metrics[index]
			local before = metricNumber(original, key)
			local after = metricNumber(output, key)
			if after < before - math.abs(before) * maxLossPct / 100 - 1e-6 then
				return false
			end
		end
		return true
	end

	local moves, respecPoints, unspent, evaluated = {}, 0, 0, 0
	local maxSeconds = tonumber(params.maxSeconds) or 20
	if maxSeconds <= 0 then error("max_seconds must be positive.") end
	local deadline = os.clock() + maxSeconds
	local timedOut, testedSwaps, incomplete = false, 0, false
	local stopReason
	local ok, err = pcall(function()
		for step = 1, maxSteps do
			if timedOut then break end
			local calcFunc, base = miscCalculator(build, useFullDPS)
			local now = os.clock()
			local stepBudget = (deadline - now) / math.min(3, maxSteps - step + 1)
			local shortlistDeadline = now + stepBudget * 0.65
			local stepDeadline = now + stepBudget
			local fast = { skipEHP = MINION_METRICS[primary] or useFullDPS, fullDPSOnly = useFullDPS,
				requirementsGems = true }
			local swaps = { requirementsGems = true }
			local function eval(override, options)
				evaluated = evaluated + 1
				local good, output = pcall(calcFunc, override, useFullDPS, options)
				return good and output or nil
			end
			local basePrimary = metricNumber(base, primary)

			-- Cheapest branches to give up, by primary-metric loss per point.
			local units, seenKeys = {}, {}
			if respecPoints < maxRespec then
				local allocatedIds = {}
				for id in pairs(spec.allocNodes) do allocatedIds[#allocatedIds + 1] = id end
				table.sort(allocatedIds)
				for _, id in ipairs(allocatedIds) do
					if os.clock() >= shortlistDeadline then incomplete = true; break end
					local node = spec.allocNodes[id]
					local unit = removalUnit(build, node, math.min(maxFreed, maxRespec - respecPoints))
					if unit and not seenKeys[unit.key] then
						seenKeys[unit.key] = true
						local output = eval({ removeNodes = unit.set }, fast)
						if output then
							unit.loss = (basePrimary - metricNumber(output, primary)) / unit.freed
							unit.acceptable = acceptable(output)
							units[#units + 1] = unit
						end
					end
				end
				table.sort(units, function(a, b)
					if a.loss ~= b.loss then return a.loss < b.loss end
					if a.acceptable ~= b.acceptable then return a.acceptable end
					if a.freed ~= b.freed then return a.freed > b.freed end
					return a.key < b.key
				end)
				for index = #units, removalPool + 1, -1 do units[index] = nil end
				local pairsLimit = math.min(#units, 6)
				for i = 1, pairsLimit do
					for j = i + 1, pairsLimit do
						local combined = unionUnits(units[i], units[j])
						if combined.freed <= maxRespec - respecPoints then
							combined.loss = (units[i].loss * units[i].freed + units[j].loss * units[j].freed)
								/ (units[i].freed + units[j].freed)
							units[#units + 1] = combined
						end
					end
				end
			end

			-- Best reachable paths, by primary-metric gain per point.
			local budget = unspent
			for _, unit in ipairs(units) do budget = math.max(budget, unit.freed + unspent) end
			local routes, additions, attributes = {}, {}, {}
			for _, node in pairs(spec.nodes) do
				if not node.alloc and not isStartNode(node) and node.type ~= "Mastery" and not node.ascendancyName then
					local path, cost = passiveRoute(spec, node)
					if path and cost <= math.min(maxCost, budget) then
						routes[#routes + 1] = { node = node, path = path, cost = cost }
					end
				end
			end
			-- Check notables and keystones first, so a partial pass reaches
			-- high-impact routes even when their node IDs come late in the tree.
			table.sort(routes, function(a, b)
				local smallA, smallB = a.node.type == "Normal", b.node.type == "Normal"
				if smallA ~= smallB then return not smallA end
				if a.cost ~= b.cost then return a.cost < b.cost end
				return a.node.id < b.node.id
			end)
			for _, route in ipairs(routes) do
				if os.clock() >= shortlistDeadline then incomplete = true; break end
				local override = pathOverride(spec, route.path, index, attributes)
				local output = eval(override, fast)
				local gain = output and metricNumber(output, primary) - basePrimary
				if gain and gain > 0 then
					route.path, route.set, route.remove = { unpack(route.path) }, override.addNodes, override.removeNodes
					route.gain = gain / math.max(1, route.cost)
					additions[#additions + 1] = route
				end
			end
			table.sort(additions, function(a, b)
				if a.gain ~= b.gain then return a.gain > b.gain end
				return a.node.id < b.node.id
			end)
			local shortlist, shortlisted = {}, {}
			for i = 1, math.min(#additions, additionPool) do
				shortlist[i], shortlisted[additions[i]] = additions[i], true
			end
			-- A larger path can have the best net gain when a branch frees
			-- enough points, even if a short path gives more per point.
			table.sort(additions, function(a, b)
				local totalA, totalB = a.gain * math.max(1, a.cost), b.gain * math.max(1, b.cost)
				if totalA ~= totalB then return totalA > totalB end
				return a.node.id < b.node.id
			end)
			for i = 1, math.min(#additions, math.ceil(additionPool / 2)) do
				if not shortlisted[additions[i]] then shortlist[#shortlist + 1] = additions[i] end
			end

			-- Test the most promising combinations first. Individual gains only
			-- set the order, since added and removed passives can interact.
			local candidates, viable = {}, {}
			local function queue(unit, addition)
				local freed = unit and unit.freed or 0
				if addition.cost > freed + unspent then return end
				if unit and not pathStaysConnected(spec, addition, unit.set) then return end
				local estimate = addition.gain * math.max(1, addition.cost) - (unit and unit.loss * freed or 0)
				candidates[#candidates + 1] = { unit = unit, addition = addition, estimate = estimate, order = #candidates }
			end
			for _, addition in ipairs(shortlist) do
				queue(nil, addition)
				for _, unit in ipairs(units) do queue(unit, addition) end
			end
			table.sort(candidates, function(a, b)
				if a.estimate ~= b.estimate then return a.estimate > b.estimate end
				return a.order < b.order
			end)
			for _, candidate in ipairs(candidates) do
				if os.clock() >= stepDeadline then incomplete = true; break end
				local unit, addition = candidate.unit, candidate.addition
				local remove = unit and unit.set or addition.remove
				if unit and addition.remove then
					remove = {}
					for node in pairs(unit.set) do remove[node] = true end
					for node in pairs(addition.remove) do remove[node] = true end
				end
				local output = eval({ addNodes = addition.set, removeNodes = remove }, swaps)
				if output then testedSwaps = testedSwaps + 1 end
				local delta = output and metricNumber(output, primary) - basePrimary
				if delta and delta > math.abs(basePrimary) * minGainPct / 100 and acceptable(output) then
					candidate.delta = delta
					viable[#viable + 1] = candidate
				end
			end
			table.sort(viable, function(a, b)
				if a.delta ~= b.delta then return a.delta > b.delta end
				return a.order < b.order
			end)
			local best, freed, spent, actual
			local stepUndo = passiveUndo(spec)
			local stepPoints = countPoints(spec)
			for attempt, candidate in ipairs(viable) do
				if attempt > 1 and os.clock() >= deadline then incomplete = true; break end
				if candidate.unit then
					for _, root in ipairs(candidate.unit.roots or { candidate.unit.root }) do
						if spec.allocNodes[root.id] then spec:DeallocNode(root) end
					end
				end
				freed = stepPoints - countPoints(spec)
				local reason = allocatePassive(spec, candidate.addition.node, index, candidate.addition.path)
				spent = countPoints(spec) - stepPoints + freed
				recalc()
				local _
				_, actual = miscCalculator(build, useFullDPS)
				if not reason and spent <= unspent + freed and respecPoints + freed <= maxRespec
					and acceptable(actual) and metricNumber(actual, primary) > basePrimary + math.abs(basePrimary) * minGainPct / 100 then
					best = candidate
					break
				end
				restorePassiveSpec(spec, stepUndo)
			end
			timedOut = os.clock() >= deadline
			if not best then
				if #viable > 0 and not timedOut then
					stopReason = "The tested swaps did not meet the constraints after recalculation."
				end
				break
			end
			respecPoints = respecPoints + freed
			unspent = unspent + freed - spent
			local notCalculated, grantedSkills, configuration = passiveDetails(best.addition.node)
			moves[#moves + 1] = {
				step = step,
				remove = best.unit and nodeNames(best.unit.set) or {},
				add = nodeNames(best.addition.set),
				target = best.addition.node.dn,
				notCalculated = notCalculated,
				grantedSkills = grantedSkills,
				configuration = configuration,
				pointsFreed = freed,
				pointsSpent = spent,
				deltas = metricDeltas(base, actual, reportKeys),
				sideEffects = sideEffects(base, actual),
			}
		end
	end)

	-- The respec plan relative to the original tree.
	local removed, added, refunded = {}, {}, 0
	for id, node in pairs(originalAlloc) do
		if not spec.allocNodes[id] then
			removed[#removed + 1] = { id = id, name = node.dn }
			refunded = refunded + nodePointCost(node)
		end
	end
	for id, node in pairs(spec.allocNodes) do
		if not originalAlloc[id] then added[#added + 1] = { id = id, name = node.dn } end
	end
	table.sort(removed, function(a, b) return a.id < b.id end)
	table.sort(added, function(a, b) return a.id < b.id end)
	local _, final = miscCalculator(build, useFullDPS)
	local result = {
		metric = primary,
		guarded = { unpack(metrics, 2) },
		sustainGuard = guardSustain and "no new cost warnings; no resource may drain faster than in the starting tree" or "off",
		resourceMargins = { before = originalMargins, after = resourceMargins(final) },
		maxLossPct = maxLossPct,
		moves = moves,
		plan = { remove = removed, add = added, pointsRefunded = refunded, unspentPoints = unspent },
		searchStopped = stopReason or ((timedOut or incomplete) and (testedSwaps == 0
			and "Search incomplete, no swap was tested." or "Time budget reached. Only evaluated swaps are ranked.")) or nil,
		testedSwaps = testedSwaps,
		summary = metricDeltas(original, final, reportKeys),
		sideEffects = sideEffects(original, final),
		note = "Check sideEffects: PoB's DPS can ignore costs such as a shorter skill duration or smaller area.",
		evaluated = evaluated,
		applied = params.apply and ok or false,
	}
	if not ok then
		result.error = tostring(err)
	end
	if not params.apply or not ok then
		restorePassiveSpec(spec, undo)
	else
		spec:AddUndoState()
	end
	return result
end

local function changePassives(spec, params, index)
	for _, ref in ipairs(params.add or {}) do
		local node = findNode(spec, ref)
		local reason = allocatePassive(spec, node, index)
		if reason then return reason, nodeRef(node) end
	end
	for _, ref in ipairs(params.remove or {}) do
		local node = findNode(spec, ref)
		if node.alloc and not isStartNode(node) then spec:DeallocNode(node) end
	end
end

function commands.tree_whatif(params)
	local build = requireBuild()
	local spec = build.spec
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life" }
	local useFullDPS = not not isValueInArray(metrics, "FullDPS")
	local index = attributeIndex(spec, params.attribute)
	local calcFunc, base = miscCalculator(build, useFullDPS)
	local before = pointsUsed(spec)
	local warningsBefore = buildWarnings(build)
	local warningsAfter
	local added, removed, uncalculated, granted, config = {}, {}, {}, {}, {}
	local function add(node)
		added[#added + 1] = node.dn
		local missing, skills, options = passiveDetails(node)
		for _, line in ipairs(missing or {}) do uncalculated[#uncalculated + 1] = line end
		for _, skill in ipairs(skills or {}) do granted[#granted + 1] = skill end
		for _, option in ipairs(options or {}) do config[#config + 1] = option end
	end
	local output, points
	if params.hypothetical then
		local path, cost = {}, 0
		for _, ref in ipairs(params.add or {}) do
			local node = findNode(spec, ref)
			if not node.alloc then
				path[#path + 1] = node
				cost = cost + nodePointCost(node)
				add(node)
			end
		end
		local override = pathOverride(spec, path, index, {})
		for _, ref in ipairs(params.remove or {}) do
			local node = findNode(spec, ref)
			if node.alloc then
				override.removeNodes = override.removeNodes or {}
				override.removeNodes[node] = true
			end
		end
		for node in pairs(override.removeNodes or {}) do removed[#removed + 1] = node.dn end
		output, warningsAfter = warningPreview(build, override, calcFunc, useFullDPS)
		points = { before = before, hypotheticalCost = cost }
	else
		local undo = passiveUndo(spec)
		local original = {}
		for id, node in pairs(spec.allocNodes) do original[id] = node.dn end
		local ok, result, blocked = pcall(function()
			local reason, node = changePassives(spec, params, index)
			if reason then return reason, node end
			for id, node in pairs(spec.allocNodes) do
				if not original[id] then add(node) end
			end
			for id, name in pairs(original) do
				if not spec.allocNodes[id] then removed[#removed + 1] = name end
			end
			points = { before = before, after = pointsUsed(spec) }
			-- Rebuild the calculator against the actual temporary tree, including any
			-- granted skills and jewel effects that allocation unlocks.
			recalc()
			warningsAfter = buildWarnings(build)
			local _, calculated = miscCalculator(build, useFullDPS)
			return calculated
		end)
		restorePassiveSpec(spec, undo)
		if not ok then error(result, 0) end
		if blocked then
			return { reachable = false, reason = result, node = blocked, points = { before = before } }
		end
		output = result
	end
	table.sort(added)
	table.sort(removed)
	return {
		reachable = not params.hypothetical,
		hypothetical = params.hypothetical or nil,
		note = params.hypothetical and "Values the requested nodes alone without paths or prerequisites." or nil,
		points = points,
		warnings = appendWarnings(whatifWarnings(base, output), newWarnings(warningsBefore, warningsAfter or {})),
		addedNodes = added,
		removedNodes = removed,
		notCalculated = #uncalculated > 0 and uncalculated or nil,
		grantedSkills = #granted > 0 and granted or nil,
		configuration = #config > 0 and config or nil,
		costWarnings = costWarnings(output),
		summary = metricDeltas(base, output, metrics),
		changed = params.detail == "full" and changedScalars(base, output) or nil,
	}
end

function commands.tree_alloc(params)
	local spec = requireBuild().spec
	local index = attributeIndex(spec, params.attribute)
	local mode = params.weaponSet
	if mode ~= nil and mode ~= 0 and mode ~= 1 and mode ~= 2 then error("Weapon set must be 0, 1 or 2.") end
	if mode and mode > 0 and spec.allocMode == nil then error("This PoB version does not support weapon-set passives.") end
	local already = {}
	if mode ~= nil then
		for _, ref in ipairs(params.add or {}) do
			local node = findNode(spec, ref)
			if node.alloc then already[#already + 1] = node.dn end
		end
	end
	local savedMode, undo = spec.allocMode, passiveUndo(spec)
	spec.allocMode = mode or savedMode
	local ok, reason, blocked = pcall(changePassives, spec, params, index)
	spec.allocMode = savedMode
	if not ok or reason then
		restorePassiveSpec(spec, undo)
		error(ok and (blocked.name .. ": " .. reason) or reason, 0)
	end
	spec:AddUndoState()
	recalc()
	local result = commands.summary()
	if #already > 0 then
		result.note = "Already allocated. The weapon set is unchanged for " .. table.concat(already, ", ") .. "."
	end
	return result
end

-- raw text to the constructor. Support both so older data versions can be compared.
local function newItem(raw, rarity, highQuality)
	local item = new("Item")
	if type(item.Item) == "function" then
		return item:Item(raw, rarity, highQuality)
	end
	return new("Item", raw, rarity, highQuality)
end

local function parseItem(text)
	local item = newItem(text)
	if not item.base then
		error("PoB could not recognise the item base. Paste the item as copied from the game (Ctrl+C), or start with 'Rarity:', name and base type lines.")
	end
	if item.jewelData and not item.jewelRadiusIndex then
		item.jewelRadiusIndex = item.jewelData.timeLostJewelRadiusOverride or item.jewelData.radiusIndex
			or item.base.jewelRadiusIndex or item.base.radiusIndex
		if not item.jewelRadiusIndex and not item.jewelRadiusLabel then
			if item.base.subType == "Radius" then
				-- A radius base starts with the smallest non-ring radius when the item
				-- text omits it. The parsed radius modifier takes priority.
				for i, radius in ipairs(data.jewelRadius or {}) do
					if radius.inner == 0 then item.jewelRadiusIndex = i; break end
				end
			elseif item.title then
				for _, raw in ipairs((data.uniques or {}).jewel or (data.uniques or {}).Jewel or {}) do
					if raw:match("^%s*([^\n]+)") == item.title then
						local label = raw:match("\nRadius: ([^\n]+)")
						for i, radius in ipairs(data.jewelRadius or {}) do
							if radius.label == label then item.jewelRadiusIndex = i; break end
						end
						break
					end
				end
			end
		end
	end
	return item
end

local function unparsedLines(item)
	local lines = {}
	for _, listName in ipairs({ "enchantModLines", "runeModLines", "implicitModLines", "explicitModLines", "crucibleModLines" }) do
		for _, modLine in ipairs(item[listName] or {}) do
			if modLine.extra then
				lines[#lines + 1] = stripColors(modLine.line)
			end
		end
	end
	return lines
end

local function itemInfo(item, slotName)
	return {
		slot = slotName,
		name = item.name,
		title = item.title,
		base = item.baseName,
		rarity = item.rarity,
		quality = item.base.quality and item.quality or nil,
		levelRequirement = item.requirements and item.requirements.level or (item.base.req and item.base.req.level) or 0,
		unsupportedLines = unparsedLines(item),
		raw = stripColors(item:BuildRaw()),
	}
end

function commands.items()
	local build = requireBuild()
	local itemsTab = build.itemsTab
	local result = {}
	for slotName, slot in pairs(itemsTab.slots) do
		local item = slot.selItemId and slot.selItemId ~= 0 and itemsTab.items[slot.selItemId]
		if item then
			local info = itemInfo(item, slotName)
			if slot.nodeId then
				info.treeSocket = slot.nodeId
				info.socketAllocated = build.spec.allocNodes[slot.nodeId] ~= nil
			end
			result[#result + 1] = info
		end
	end
	table.sort(result, function(a, b) return a.slot < b.slot end)
	return { items = result }
end

local function primarySlot(item)
	if item.type == "Focus" then return "Weapon 2" end
	if item.type == "Charm" then return "Charm 1" end
	if item.type == "Flask" and item.baseName:find("Mana Flask", 1, true) then return "Flask 2" end
	return item:GetPrimarySlot()
end

function commands.parse_item(params)
	local item = parseItem(params.text)
	local info = itemInfo(item, primarySlot(item))
	info.modLines = {}
	for _, listName in ipairs({ "enchantModLines", "runeModLines", "implicitModLines", "explicitModLines" }) do
		for _, modLine in ipairs(item[listName] or {}) do
			info.modLines[#info.modLines + 1] = { kind = listName:gsub("ModLines", ""), line = stripColors(modLine.line), understood = not modLine.extra }
		end
	end
	return info
end

local function resolveSlot(itemsTab, name)
	local slots = {}
	for slot in pairs(itemsTab.slots) do
		if name and slot:lower() == name:lower() then return slot end
		if not slot:find("Jewel") then slots[#slots + 1] = slot end
	end
	table.sort(slots)
	error("Unknown item slot: " .. tostring(name) .. ". Valid slots: " .. table.concat(slots, ", ")
		.. " and Jewel <passive socket ID>")
end

function commands.item_slot(params)
	return { slot = resolveSlot(requireBuild().itemsTab, params.slot) }
end

local function validateSlot(itemsTab, item, slot)
	if not itemsTab:IsItemValidForSlot(item, slot) then
		error(tostring(item.baseName) .. " cannot be equipped in " .. slot)
	end
end

local ringNames
local function radiusName(index, radius)
	if not radius then return nil end
	if radius.inner == 0 then return radius.label end
	if not ringNames then
		ringNames = {}
		for _, raw in ipairs((data.uniques or {}).jewel or (data.uniques or {}).Jewel or {}) do
			for name in raw:gmatch("Only affects Passives in ([^\n]+)") do
				local mods = modLib.parseMod("Only affects Passives in " .. name)
				for _, mod in ipairs(mods or {}) do
					if mod.name == "JewelData" and mod.value.key == "radiusIndex" then
						ringNames[mod.value.value] = name
					end
				end
			end
		end
	end
	return ringNames[index] or ("Ring " .. radius.inner .. "-" .. radius.outer)
end

local function socketRadii(spec, node, detailed)
	local results, previous, previousWasRing = {}, {}, false
	if node.sinister or node.noRadius or node.containJewelSocket then return results end
	for index, radius in ipairs(data.jewelRadius or {}) do
		local isRing = radius.inner > 0
		if isRing ~= previousWasRing then previous = {} end
		previousWasRing = isRing
		local members = node.nodesInRadius and node.nodesInRadius[index]
		if members then
			local notable, small, allocatedNotable, allocatedSmall = 0, 0, 0, 0
			local names, current = {}, {}
			for id in pairs(members) do
				local member = spec.nodes[id]
				if member and member.type == "Notable" then
					notable = notable + 1
					if member.alloc then allocatedNotable = allocatedNotable + 1 end
					if detailed then
						names[#names + 1] = { id = id, name = member.dn, allocated = member.alloc or false,
							added = not previous[id] or nil }
						current[id] = true
					end
				elseif member and member.type == "Normal" and not member.isAttribute then
					small = small + 1
					if member.alloc then allocatedSmall = allocatedSmall + 1 end
				end
			end
			local row = { radius = radiusName(index, radius), coverage = string.format("%d/%d notables, %d/%d small",
				allocatedNotable, notable, allocatedSmall, small) }
			if detailed then
				table.sort(names, function(a, b)
					if a.allocated ~= b.allocated then return a.allocated end
					if a.name ~= b.name then return a.name < b.name end
					return a.id < b.id
				end)
				row.notables = names
				previous = current
			end
			results[#results + 1] = detailed and row or string.format("%d/%d,%d/%d",
				allocatedNotable, notable, allocatedSmall, small)
		end
	end
	return results
end

local function socketInfo(build, slot, detailed)
	local spec = build.spec
	local node = spec.nodes[slot.nodeId]
	local _, cost, reason = passiveRoute(spec, node)
	local held = build.itemsTab.items[slot.selItemId]
	return {
		id = node.id, name = node.dn, slot = slot.slotName, allocated = node.alloc or false,
		points = cost, reason = reason, holds = held and held.name,
		sinister = node.sinister or false,
		noRadius = (not node.nodesInRadius or node.noRadius or node.sinister or node.containJewelSocket) and true or false,
		radii = socketRadii(spec, node, detailed),
	}
end

local function changesTree(item)
	local jewel = item and item.jewelData
	return jewel and (jewel.conqueredBy or jewel.intuitiveLeapLike or jewel.alternateClassStart
		or jewel.fromNothingKeystone or item.clusterJewel)
end

local function openedPassives(build, socket, calc, base, metrics, full)
	local spec = build.spec
	local results = {}
	local index, attributes = attributeIndex(spec), {}
	for _, node in pairs(spec.nodes) do
		if not node.alloc and (node.type == "Notable" or node.type == "Keystone")
			and (not node.pathDist or node.pathDist > nodePointCost(node))
			and isValueInArray(node.intuitiveLeapLikesAffecting or {}, socket) then
			local path, cost = passiveRoute(spec, node)
			if path then
				clearRadiusCache()
				local output = calc(pathOverride(spec, path, index, attributes), full)
				results[#results + 1] = { node = nodeRef(node), points = cost,
					gain = metricDeltas(base, output, { metrics[1] })[metrics[1]].delta,
					notCalculated = passiveDetails(node) }
			end
		end
	end
	table.sort(results, function(a, b)
		if a.gain ~= b.gain then return a.gain > b.gain end
		return a.node.id < b.node.id
	end)
	for i = #results, 4, -1 do results[i] = nil end
	return results
end

local function freshCalculator(build, full)
	local engine = build.calcsTab.calcs
	if not engine or not engine.getMiscCalculator then
		recalc()
		return miscCalculator(build, full)
	end
	clearRadiusCache()
	local calculate, base = engine.getMiscCalculator(build)
	if full then
		clearRadiusCache()
		base = calculate({}, true)
	end
	return calculate, base
end

local function withSocketedJewel(build, node, slot, item, full, callback)
	local spec, tab = build.spec, build.itemsTab
	local priorId, priorJewel = slot.selItemId, spec.jewels[node.id]
	local old = tab.items[priorId]
	local cluster = item.clusterJewel or (old and old.clusterJewel)
	local engine = build.calcsTab.calcs
	local undo = cluster and passiveUndo(spec)
	local alloc = copyTable(spec.allocNodes, true)
	local overrides = copyTable(spec.hashOverrides or {}, true)
	local masteries = copyTable(spec.masterySelections or {}, true)
	local modes, jewelLimits = {}, {}
	for id, allocated in pairs(alloc) do modes[id] = allocated.allocMode end
	for _, existing in pairs(tab.items) do
		if existing.jewelData then
			jewelLimits[#jewelLimits + 1] = { existing.jewelData, existing.jewelData.limitDisabled }
		end
	end
	local itemId = 1
	while tab.items[itemId] do itemId = itemId + 1 end
	local ok, result, beforePath, opened = pcall(function()
		local reason = allocatePassive(spec, node, attributeIndex(spec))
		if reason then error(reason) end
		local _, before = freshCalculator(build, full)
		tab.items[itemId] = item
		if cluster then
			slot:SetSelItemId(itemId)
		else
			-- Radius and alternate-start jewels need the real selection, but do
			-- not change the cluster jewel graph.
			slot.selItemId, spec.jewels[node.id] = itemId, itemId
			spec:BuildAllDependsAndPaths()
		end
		return callback(before)
	end)
	if cluster then slot:SetSelItemId(priorId) end
	slot.selItemId, spec.jewels[node.id] = priorId, priorJewel
	tab.items[itemId] = nil
	for _, saved in ipairs(jewelLimits) do saved[1].limitDisabled = saved[2] end
	if cluster then
		restorePassiveSpec(spec, undo)
	else
		for id, allocated in pairs(spec.allocNodes) do
			if not alloc[id] then allocated.alloc, allocated.allocMode = false, 0 end
		end
		for id, allocated in pairs(alloc) do
			allocated.alloc, allocated.allocMode = true, modes[id]
		end
		spec.allocNodes, spec.hashOverrides, spec.masterySelections = alloc, overrides, masteries
		spec:BuildAllDependsAndPaths()
		if not engine or not engine.getMiscCalculator then recalc() end
	end
	if not ok then error(result, 0) end
	return result, beforePath, opened
end

local function evaluateJewel(build, slot, item, metrics, calc, base, includeOpened, warningsBefore)
	local spec = build.spec
	local node = spec.nodes[slot.nodeId]
	local path, cost, reason = passiveRoute(spec, node)
	if not path then return { reachable = false, reason = reason, slot = slot.slotName } end
	if not build.itemsTab:IsItemValidForSlot(item, slot.slotName) then
		return { reachable = false, reason = "PoB does not allow this jewel in this socket.", slot = slot.slotName }
	end
	local full = metrics[1] == "FullDPS"
	if not item.jewelRadiusIndex and (item.jewelRadiusLabel or item.jewelData.conqueredBy
		or item.jewelData.intuitiveLeapLike or item.jewelData.fromNothingKeystone) then
		return { reachable = false, reason = "PoB could not determine this jewel's radius.", slot = slot.slotName }
	end
	local old = build.itemsTab.items[slot.selItemId]
	local output, withPath, opened, warningsAfter
	if changesTree(item) or changesTree(old) then
		clearRadiusCache()
		item.jewelData.limitDisabled = nil
		output, withPath, opened = withSocketedJewel(build, node, slot, item, full, function(before)
			local evaluate, after = freshCalculator(build, full)
			if item.jewelData.limitDisabled then
				-- The calculator detects the limit after the tree was rebuilt.
				spec:BuildAllDependsAndPaths()
				evaluate, after = freshCalculator(build, full)
			end
			local opens = includeOpened and (item.jewelData.intuitiveLeapLike or item.jewelData.fromNothingKeystone)
				and openedPassives(build, node, evaluate, after, metrics, full) or nil
			if warningsBefore then
				local _
				clearRadiusCache()
				_, warningsAfter = warningPreview(build, {}, evaluate, false)
			end
			return after, before, opens
		end)
	else
		local override = pathOverride(spec, path, attributeIndex(spec), {})
		clearRadiusCache()
		withPath = #path > 0 and calc(override, full) or base
		override.repSlotName, override.repItem = slot.slotName, item
		clearRadiusCache()
		if warningsBefore then
			output, warningsAfter = warningPreview(build, override, calc, full)
		else
			output = calc(override, full)
		end
	end
	local note = #path > 0 and "Includes the path to allocate this socket." or nil
	local function addNote(line)
		note = note and (note .. " " .. line) or line
	end
	if item.jewelData.conqueredBy then
		addNote("PoB applies the Timeless changes it implements. Seed-specific replacements and bonuses can be missing.")
	end
	if item.jewelRadiusIndex and (node.sinister or node.noRadius or not node.nodesInRadius) then
		addNote("PoB does not calculate radius effects in this socket.")
	end
	if item.jewelData.limitDisabled then addNote("PoB disabled this jewel because its limit is already reached.") end
	return {
		id = node.id, slot = slot.slotName, reachable = true, points = cost,
		allocated = #path == 0, radius = radiusName(item.jewelRadiusIndex,
			item.jewelRadiusIndex and (data.jewelRadius or {})[item.jewelRadiusIndex]),
		jewelOnly = metricDeltas(withPath, output, metrics),
		withPath = metricDeltas(base, output, metrics), opened = opened,
		warnings = warningsAfter and newWarnings(warningsBefore, warningsAfter) or nil,
		alternateStart = not item.jewelData.limitDisabled and item.jewelData.alternateClassStart or nil,
		note = note,
	}, output
end

local function jewelSlots(build, socket)
	local slots = {}
	local filter = socket and tostring(socket):gsub("^Jewel ", ""):gsub("^node%-", "")
	for id, slot in pairs(build.itemsTab.sockets or {}) do
		if build.spec.nodes[id] and (not filter or tostring(id) == filter) then
			slots[#slots + 1] = slot
		end
	end
	table.sort(slots, function(a, b) return a.nodeId < b.nodeId end)
	if socket and #slots == 0 then error("Unknown tree socket: " .. tostring(socket)) end
	return slots
end

function commands.jewel_sockets(params)
	local build = requireBuild()
	local slots = jewelSlots(build, params.socket)
	local results = {}
	if not params.jewel then
		for _, slot in ipairs(slots) do
			results[#results + 1] = socketInfo(build, slot, params.socket ~= nil)
		end
		table.sort(results, function(a, b)
			if a.points ~= b.points then return (a.points or math.huge) < (b.points or math.huge) end
			return a.id < b.id
		end)
		local radii = {}
		if not params.socket then
			for index, radius in ipairs(data.jewelRadius or {}) do radii[index] = radiusName(index, radius) end
		end
		return { sockets = results, radii = not params.socket and radii or nil,
			coverage = not params.socket and "Allocated/total notables, allocated/total small passives, in radius order." or nil }
	end
	local item = parseItem(params.jewel)
	if item.type ~= "Jewel" then error("Provide the copied text of a jewel.") end
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life" }
	local primary = metrics[1]
	local calc, base = miscCalculator(build, primary == "FullDPS")
	for _, slot in ipairs(slots) do
		local row = evaluateJewel(build, slot, item, metrics, calc, base, params.socket ~= nil)
		if row.reachable or params.socket then results[#results + 1] = row end
	end
	table.sort(results, function(a, b)
		local aGain, bGain = a.withPath[primary].delta, b.withPath[primary].delta
		if aGain ~= bGain then return aGain > bGain end
		if a.points ~= b.points then return a.points < b.points end
		return a.id < b.id
	end)
	clearRadiusCache()
	local evaluated = #results
	if not params.socket then
		for i = evaluated, 9, -1 do results[i] = nil end
	end
	return { item = itemInfo(item), metric = primary, sockets = results, evaluated = evaluated,
		note = #results == 0 and "No compatible tree socket is reachable." or nil }
end

local function slotItem(itemsTab, slotName)
	local slot = itemsTab.slots[slotName]
	return slot and itemsTab.items[slot.selItemId]
end

local function prepareItem(build, item, slotName, carryOver, characterLevel)
	local itemsTab = build.itemsTab
	validateSlot(itemsTab, item, slotName)
	local carried = { requested = not not carryOver }
	if carryOver and slotItem(itemsTab, slotName) then
		if not itemsTab.CopyAnointsAndAugments then
			carried.warning = "This PoB version does not support carrying over runes or anoints."
		else
			local previousRunes = copyTable(item.runes or {})
			local hadEnchant = #(item.enchantModLines or {}) > 0
			local modifiable = not (item.corrupted or item.mirrored or item.sanctified)
			itemsTab:CopyAnointsAndAugments(item, modifiable, false, slotName)
			local runeRequirements = {}
			if characterLevel and itemsTab.GetValidRunesForItem then
				for _, rune in ipairs(itemsTab:GetValidRunesForItem(item)) do runeRequirements[rune.name] = rune.req end
			end
			local runes, anoints, skipped = {}, {}, {}
			for index, rune in ipairs(item.runes or {}) do
				if rune ~= "None" and rune ~= previousRunes[index] then
					if characterLevel and (not runeRequirements[rune] or runeRequirements[rune] > characterLevel) then
						item.runes[index] = "None"
						skipped[#skipped + 1] = rune
					else
						runes[#runes + 1] = rune
					end
				end
			end
			if #skipped > 0 then
				if item.requirements then item.requirements.runeLevel = 0 end
				item:UpdateRunes()
				item:BuildAndParseRaw()
				carried.skippedRunes = skipped
			end
			if not hadEnchant then
				local limit = item.canHaveFourEnchants and 4 or item.canHaveThreeEnchants and 3
					or item.canHaveTwoEnchants and 2 or 1
				local legal = {}
				for _, line in ipairs(item.enchantModLines or {}) do
					local text = stripColors(line.line)
					if #legal < limit and text:match("^Allocates ") then
						legal[#legal + 1] = line
						anoints[#anoints + 1] = text
					end
				end
				if #legal < #(item.enchantModLines or {}) then
					item.enchantModLines = legal
					if item.BuildAndParseRaw then item:BuildAndParseRaw() else item:BuildModList() end
				end
			end
			if #runes > 0 then carried.runes = runes end
			if #anoints > 0 then carried.anoints = anoints end
		end
	end

	local displaced
	local suffix = slotName:match("^Weapon 1(.*)$")
	if suffix then
		local otherSlot = "Weapon 2" .. suffix
		local otherItem = slotItem(itemsTab, otherSlot)
		if otherItem then
			-- Let PoB check the pairing with the replacement as the main hand.
			local candidateId = -1
			local itemSet = setmetatable({ [slotName] = { selItemId = candidateId } }, { __index = itemsTab.activeItemSet })
			local previous = itemsTab.items[candidateId]
			itemsTab.items[candidateId] = item
			local ok, valid = pcall(itemsTab.IsItemValidForSlot, itemsTab, otherItem, otherSlot, itemSet)
			itemsTab.items[candidateId] = previous
			if not ok then error(valid) end
			if not valid then displaced = { slot = otherSlot, name = otherItem.title or otherItem.name } end
		end
	end
	return carried, displaced
end

local function itemSwapSkills(build, item, slotName, displaced)
	local player = build.calcsTab.mainEnv.player
	local main = player.mainSkill
	local matches, affected, skillsLost = {}, {}, {}
	for _, grant in ipairs(item.grantedSkills or {}) do
		matches[grant.skillId] = grant
	end
	local lostMain, retainedMain
	for _, group in ipairs(build.skillsTab.socketGroupList) do
		if group.sourceItem and (group.slot == slotName or (displaced and group.slot == displaced.slot)) then
			local first = group.gemList[1]
			local grant = first and group.slot == slotName and matches[first.skillId]
			affected[group] = grant or false
			if not grant and first then
				skillsLost[#skillsLost + 1] = first.nameSpec
			end
			if main and main.socketGroup == group then
				if grant then
					retainedMain = { skillId = grant.skillId, effectId = main.activeEffect.grantedEffect.id }
				else
					lostMain = main.activeEffect.grantedEffect.name
				end
			end
		end
	end
	table.sort(skillsLost)
	return affected, matches, #skillsLost > 0 and skillsLost or nil, lostMain, retainedMain
end

local function previewGroups(build, item, slotName, affected, grants)
	local skillsTab = build.skillsTab
	local oldGroups = skillsTab.socketGroupList
	local groups = {}
	local function copyGroup(group)
		local copy = copyTable(group or {}, true)
		copy.gemList = {}
		for i, gem in ipairs(group and group.gemList or {}) do
			copy.gemList[i] = copyTable(gem, true)
		end
		return copy
	end
	local function grantedGroup(group, grant)
		local copy = copyGroup(group)
		copy.source, copy.sourceItem, copy.slot = grant.source or "Item", item, slotName
		local weaponSet = build.itemsTab.slots[slotName].weaponSet
		if not group and weaponSet then
			copy.set1, copy.set2 = weaponSet == 1, weaponSet == 2
		end
		if not group then copy.enabled = true end
		copy.noSupports = grant.noSupports
		local first = copy.gemList[1] or {}
		copy.gemList[1] = first
		first.skillId, first.gemId = grant.skillId, nil
		first.level, first.sourceLevel, first.quality = grant.level, grant.level, 0
		first.enabled, first.count, first.fromItem = true, 1, true
		first.enableGlobal1, first.enableGlobal2 = true, true
		first.noReservation, first.noSupports = grant.noReservation, grant.noSupports
		first.triggered, first.triggerChance = grant.triggered, grant.triggerChance
		skillsTab:ProcessSocketGroup(copy)
		return copy
	end
	for index, group in ipairs(oldGroups) do
		local change = affected[group]
		if change then
			groups[index] = grantedGroup(group, change)
			grants[change.skillId] = nil
		elseif change == false then
			groups[index] = { enabled = false, gemList = {}, set1 = group.set1, set2 = group.set2 }
		else
			-- Calculations can change a granted gem's effective level. Keep those changes temporary.
			groups[index] = copyGroup(group)
		end
	end
	for _, grant in ipairs(item.grantedSkills or {}) do
		if grants[grant.skillId] then
			groups[#groups + 1] = grantedGroup(nil, grant)
			grants[grant.skillId] = nil
		end
	end
	return groups
end

local function itemSwapOutput(build, item, slotName, displaced, calcFunc, useFullDPS, affected, grants, skipWarnings)
	local itemsTab, skillsTab = build.itemsTab, build.skillsTab
	local oldGroups, oldMain = skillsTab.socketGroupList, build.mainSocketGroup
	local groups = (next(affected) or next(grants)) and previewGroups(build, item, slotName, affected, copyTable(grants))
	local offHand = displaced and itemsTab.slots[displaced.slot]
	local offHandId = offHand and offHand.selItemId
	if offHand then offHand.selItemId = 0 end
	local override = { repSlotName = slotName, repItem = item }
	local slot, oldId, previous
	if slotName:match("^Weapon 1") then
		-- PoB's generic override treats even sceptres as two-handed.
		slot = itemsTab.slots[slotName]
		oldId, previous = slot.selItemId, itemsTab.items[-1]
		itemsTab.items[-1], slot.selItemId = item, -1
		override = {}
	end
	if groups then skillsTab.socketGroupList = groups end
	local ok, output, warnings = pcall(function()
		if skipWarnings then return calcFunc(override, useFullDPS) end
		return warningPreview(build, override, calcFunc, useFullDPS)
	end)
	skillsTab.socketGroupList, build.mainSocketGroup = oldGroups, oldMain
	if slot then itemsTab.items[-1], slot.selItemId = previous, oldId end
	if offHand then offHand.selItemId = offHandId end
	if not ok then error(output) end
	return output, warnings
end

function commands.item_whatif(params)
	local build = requireBuild()
	local item = parseItem(params.text)
	local slotName = (params.slot or item.type ~= "Jewel")
		and resolveSlot(build.itemsTab, params.slot or primarySlot(item))
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life", "EnergyShield" }
	local useFullDPS = not not isValueInArray(metrics, "FullDPS")
	local calcFunc, base = miscCalculator(build, useFullDPS)
	local slot = build.itemsTab.slots[slotName]
	local warningsBefore = buildWarnings(build)
	if item.type == "Jewel" and (not params.slot or (slot and slot.nodeId)) then
		local best, bestOutput
		for _, candidate in ipairs(params.slot and { slot } or jewelSlots(build)) do
			if params.slot or build.spec.allocNodes[candidate.nodeId] then
				local row, output = evaluateJewel(build, candidate, item, metrics, calcFunc, base, false, warningsBefore)
				if params.slot or (row.reachable and (not best
					or row.withPath[metrics[1]].delta > best.withPath[metrics[1]].delta)) then
					best, bestOutput = row, output
				end
			end
		end
		if not best then
			return { reachable = false, reason = "No compatible allocated tree socket. Pass an explicit Jewel <id> slot or use jewel_sockets." }
		end
		best.item = itemInfo(item, best.slot)
		best.summary = best.withPath
		best.withPath = nil
		clearRadiusCache()
		if bestOutput then
			best.warnings = appendWarnings(whatifWarnings(base, bestOutput, unparsedLines(item)), best.warnings)
			local equipped = build.itemsTab.items[build.itemsTab.slots[best.slot].selItemId]
			best.replacedItem = equipped and itemInfo(equipped, best.slot) or dkjson.null
			if params.detail == "full" then best.changed = changedScalars(base, bestOutput) end
		end
		return best
	end
	local function evaluate(slotName, candidate)
		local carried, displaced = prepareItem(build, candidate, slotName, params.carryOver)
		local equipped = slotItem(build.itemsTab, slotName)
		local affected, grants, skillsLost, lost = itemSwapSkills(build, candidate, slotName, displaced)
		local result = {
			slot = slotName, item = itemInfo(candidate, slotName), carryOver = carried,
			displaced = displaced, skillsLost = skillsLost, replacedItem = equipped and itemInfo(equipped, slotName) or dkjson.null,
		}
		if lost then
			result.mainSkillLost = lost
			result.warning = lost .. " is granted by the item being removed. Select another main skill to compare damage."
			return result
		end
		local output, warnings = itemSwapOutput(build, candidate, slotName, displaced, calcFunc, useFullDPS, affected, grants)
		local mainSkill = describeMainSkill(build)
		result.triggerWarning = mainSkill and mainSkill.triggerWarning
		result.summary = metricDeltas(base, output, metrics)
		result.warnings = appendWarnings(whatifWarnings(base, output, unparsedLines(candidate)), newWarnings(warningsBefore, warnings))
		result.changed = params.detail == "full" and changedScalars(base, output) or nil
		result.costWarnings = costWarnings(output)
		if candidate.base.quality and candidate.quality and candidate.quality < 20 and candidate.type ~= "Charm"
			and not (candidate.corrupted or candidate.mirrored or candidate.sanctified) then
			candidate.quality = 20
			candidate:BuildModList()
			local qualityOutput = itemSwapOutput(build, candidate, slotName, displaced, calcFunc, useFullDPS, affected, grants, true)
			result.at20Quality = metricDeltas(base, qualityOutput, metrics)
		end
		return result
	end
	local first = evaluate(slotName, item)
	if params.slot == nil and slotName == "Ring 1" and build.itemsTab.slots["Ring 2"]
		and build.itemsTab:IsItemValidForSlot(item, "Ring 2") then
		local second = evaluate("Ring 2", parseItem(params.text))
		if second.summary and (not first.summary or second.summary[metrics[1]].delta > first.summary[metrics[1]].delta) then
			first, second = second, first
		end
		first.alternate = second
	end
	return first
end

function commands.equip_item(params)
	local build = requireBuild()
	local itemsTab = build.itemsTab
	local item = parseItem(params.text)
	local slotName = resolveSlot(itemsTab, params.slot or primarySlot(item))
	local carried, displaced = prepareItem(build, item, slotName, params.carryOver)
	local previous = describeMainSkill(build)
	local _, _, skillsLost, _, retained = itemSwapSkills(build, item, slotName, displaced)
	itemsTab:AddItem(item, true)
	if displaced then itemsTab.slots[displaced.slot]:SetSelItemId(0) end
	itemsTab.slots[slotName]:SetSelItemId(item.id)
	itemsTab:PopulateSlots()
	itemsTab:AddUndoState()
	recalc()
	if retained then
		for index, group in ipairs(build.skillsTab.socketGroupList) do
			local first = group.gemList[1]
			if group.sourceItem == item and group.slot == slotName and first and first.skillId == retained.skillId then
				for activeIndex, skill in ipairs(group.displaySkillList or {}) do
					if skill.activeEffect.grantedEffect.id == retained.effectId then
						selectMainSkill(build, index, activeIndex)
						break
					end
				end
				break
			end
		end
	end
	local summary = commands.summary()
	local changed = previous and (not summary.mainSkill or previous.id ~= summary.mainSkill.id)
	return {
		equipped = itemInfo(item, slotName), summary = summary, carryOver = carried, displaced = displaced, skillsLost = skillsLost,
		mainSkillChanged = changed and { before = previous.name, after = summary.mainSkill and summary.mainSkill.name } or nil,
	}
end

function commands.unique_search(params)
	local query = (params.query or ""):lower()
	local results = {}
	-- data.uniques maps an item type to a list of unique item texts; the first line is the name.
	for itemType, list in pairs(data.uniques or {}) do
		for _, raw in ipairs(list) do
			if type(raw) == "string" and raw:lower():find(query, 1, true) then
				local name, base = raw:match("^%s*([^\n]+)\n%s*([^\n]+)")
				results[#results + 1] = { name = name, base = base, type = itemType, raw = stripColors(raw) }
			end
		end
	end
	table.sort(results, function(a, b) return a.name < b.name end)
	local limit = tonumber(params.limit) or 10
	local trimmed = {}
	for index = 1, math.min(limit, #results) do
		trimmed[index] = results[index]
	end
	return { total = #results, results = trimmed }
end

-- Item library ----------------------------------------------------------------

-- Strip PoB's {tags:...}, {variant:...} and similar prefixes from a modifier line.
local function bareLine(line)
	local text = line or ""
	while true do
		local stripped = text:gsub("^{[^}]*}", "", 1)
		if stripped == text then
			break
		end
		text = stripped
	end
	return stripColors(text)
end

-- A modifier line belongs to the current variant when it has no variant list or lists it.
local function inCurrentVariant(item, modLine)
	if not modLine.variantList or not item.variant then
		return true
	end
	return modLine.variantList[item.variant] == true
end

local uniqueLibraryCache

-- Every unique PoB knows, parsed with PoB's own item parser and reduced to its current variant.
function commands.unique_library()
	if uniqueLibraryCache then
		return uniqueLibraryCache
	end
	local list = {}
	for itemType, entries in pairs(data.uniques or {}) do
		for _, raw in ipairs(entries) do
			if type(raw) == "string" then
				local ok, item = pcall(newItem, raw, "UNIQUE", true)
				if ok and item and item.base then
					local entry = {
						name = item.title or item.name,
						base = item.baseName,
						type = item.type,
						file = itemType,
						slot = primarySlot(item),
						levelRequirement = (item.requirements and item.requirements.level) or (item.base.req and item.base.req.level) or 0,
						baseLevelRequirement = item.base.req and item.base.req.level or 0,
						attributeRequirements = item.base.req and { str = item.base.req.str, dex = item.base.req.dex, int = item.base.req.int } or nil,
						source = item.source and stripColors(item.source) or nil,
						league = item.league,
						variant = item.variantList and item.variantList[item.variant] or nil,
						variantCount = item.variantList and #item.variantList or 1,
						implicits = {},
						explicits = {},
						unsupported = {},
					}
					for _, pair in ipairs({ { "implicitModLines", entry.implicits }, { "explicitModLines", entry.explicits } }) do
						for _, modLine in ipairs(item[pair[1]] or {}) do
							if inCurrentVariant(item, modLine) then
								local text = bareLine(modLine.line)
								pair[2][#pair[2] + 1] = text
								if modLine.extra then
									entry.unsupported[#entry.unsupported + 1] = text
								end
							end
						end
					end
					list[#list + 1] = entry
				end
			end
		end
	end
	table.sort(list, function(a, b)
		if a.name ~= b.name then
			return a.name < b.name
		end
		return a.base < b.base
	end)
	uniqueLibraryCache = { uniques = list, count = #list }
	return uniqueLibraryCache
end

-- Build Planner inputs from the active tree, skill set and item set.
function commands.build_plan_input()
	local build = requireBuild()
	local spec = build.spec
	local ascendancy = spec.curClass.classes[spec.curAscendClassId]
	local ascendancyId = ascendancy and ascendancy.internalId
	if ascendancyId == "" then ascendancyId = nil end
	local function linkedIds(node)
		local links = {}
		for _, neighbour in ipairs(node and node.linked or {}) do
			links[#links + 1] = neighbour.id
		end
		return links
	end
	local nodes = {}
	for _, node in pairs(spec.allocNodes) do
		if node.type ~= "ClassStart" and node.type ~= "AscendClassStart" then
			nodes[#nodes + 1] = {
				id = node.id,
				gameId = node.id < 65536 and node.stringId or nil,
				name = node.dn,
				type = node.type,
				links = linkedIds(node),
				weaponSet = node.allocMode,
				ascendancy = node.ascendancyName,
			}
		end
	end
	table.sort(nodes, function(a, b) return a.id < b.id end)

	local function grantedSources(name)
		local sources, grantingNodes = {}, {}
		for _, node in pairs(spec.nodes) do
			for _, line in ipairs(node.sd or {}) do
				if stripColors(line) == "Grants Skill: " .. name then
					sources[node.dn] = true
					grantingNodes[#grantingNodes + 1] = { id = node.id, name = node.dn }
				end
			end
		end
		for baseName, base in pairs(build.data.itemBases or {}) do
			for line in (base.implicit or ""):gmatch("[^\n]+") do
				local plain = stripColors(line)
				while plain:match("^%b{}") do plain = plain:gsub("^%b{}%s*", "") end
				local granted = plain:match("^Grants Skill: (.+)$")
				if granted then
					granted = granted:gsub("^Level %b() ", ""):gsub("^Level %d+ ", "")
					if granted == name then sources[baseName] = true end
				end
			end
		end
		local result = {}
		for source in pairs(sources) do result[#result + 1] = source end
		table.sort(result)
		table.sort(grantingNodes, function(a, b) return a.id < b.id end)
		return result, grantingNodes
	end
	local groups = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		local gems = {}
		local mainSkill = index == build.mainSocketGroup
			and (group.displaySkillList or {})[group.mainActiveSkill or 1]
		local mainGem = mainSkill and mainSkill.activeEffect.srcInstance
		for _, instance in ipairs(group.gemList) do
			local gem = instance.gemData
			local effect = gem and gem.grantedEffect
			local tier = gem and (gem.Tier or gem.tier)
			local support = effect and effect.support or false
			local minGemLevel = support and 1 or tier
			local requirement = effect and effect.levels and effect.levels[minGemLevel or 1]
			local sources, grantingNodes
			if not support and (group.source or not tier or tier == 0) then
				sources, grantingNodes = grantedSources(gem and gem.name or instance.nameSpec)
			end
			gems[#gems + 1] = {
				name = gem and gem.name or instance.nameSpec,
				id = gem and gem.gameId,
				tier = tier,
				level = requirement and requirement.levelRequirement,
				sources = sources,
				grantingNodes = grantingNodes,
				support = support,
				meta = gem and gem.tags and gem.tags.meta or false,
				enabled = instance.enabled ~= false,
				lineage = gem and gem.tags and gem.tags.lineage or false,
				main = instance == mainGem,
			}
		end
		if #gems > 0 then
			groups[#groups + 1] = {
				index = index, isMain = index == build.mainSocketGroup,
				enabled = group.enabled ~= false, source = group.source, gems = gems,
			}
		end
	end

	local questRewards = {}
	for _, reward in ipairs(build.data.questRewards or {}) do
		if reward.Act and reward.questPoints and reward.AreaLevel then
			questRewards[#questRewards + 1] = {
				act = reward.Act,
				name = reward.Info or reward.Area,
				level = reward.AreaLevel,
				points = reward.questPoints,
				weapon_set_points = reward.Stat and reward.Stat:find("Weapon Set", 1, true) and reward.questPoints or 0,
			}
		end
	end

	return {
		name = build.buildName,
		class = spec.curClassName,
		ascendancy = ascendancyId,
		ascendancyName = ascendancyId and spec.curAscendClassName,
		root = spec.curClass.startNodeId,
		rootLinks = linkedIds(spec.nodes[spec.curClass.startNodeId]),
		ascendancyRoot = ascendancy and ascendancy.startNodeId,
		ascendancyRootLinks = linkedIds(ascendancy and spec.nodes[ascendancy.startNodeId]),
		nodes = nodes,
		groups = groups,
		items = commands.items().items,
		inventorySlots = build.data.buildFileInventorySlotMap,
		questRewards = questRewards,
	}
end

-- Data versions -----------------------------------------------------------------

-- Gems, the latest passive tree's notables and keystones, and uniques, for comparing two PoB
-- versions. Needs no build.
function commands.data_catalog()
	local gems = {}
	for id, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		if effect and not effect.hidden and gem.name then
			local info = grantedEffectInfo(effect, 20)
			gems[id] = {
				name = gem.name,
				support = effect.support or false,
				tags = gem.tagString,
				description = effect.description,
				castTime = info.castTime,
				levelData = info.levelData,
				statSets = info.statSets,
			}
		end
	end
	local tree = main:LoadTree(latestTreeVersion)
	local nodes = {}
	for _, node in pairs(tree and tree.nodes or {}) do
		if node.dn and (node.type == "Notable" or node.type == "Keystone") then
			local key = (node.ascendancyName and (node.ascendancyName .. ": ") or "") .. node.dn
			nodes[key] = { type = node.type, ascendancy = node.ascendancyName, stats = plain(node.sd or {}) }
		end
	end
	return {
		treeVersion = latestTreeVersion,
		treeVersions = plain(treeVersionList),
		gems = gems,
		nodes = nodes,
		uniques = commands.unique_library().uniques,
	}
end

-- Convert the loaded build's tree to the latest tree version, as PoB's tree selector does, and
-- report which allocated nodes did not survive. The build stays converted in this bridge.
-- params.version picks another tree version (used by tests).
function commands.tree_convert(params)
	local build = requireBuild()
	local spec = build.spec
	local from = spec.treeVersion
	local target = (params and params.version) or latestTreeVersion
	if not isValueInTable(treeVersionList, target) then
		error("Unknown tree version: " .. tostring(target))
	end
	local before = {}
	local pointsBefore = countPoints(spec)
	for id, node in pairs(spec.allocNodes) do
		before[id] = node.dn or tostring(id)
	end
	if from == target then
		return { from = from, to = from, converted = false, lost = {}, pointsBefore = pointsBefore, pointsAfter = pointsBefore }
	end
	if not build.treeTab.ConvertToVersion then
		error("This Path of Building engine cannot convert the passive tree. Run data_update.")
	end
	build.treeTab:ConvertToVersion(target, true, false, true)
	spec = build.spec
	recalc()
	local lost = {}
	for id, name in pairs(before) do
		if not spec.allocNodes[id] then
			lost[#lost + 1] = { id = id, name = name }
		end
	end
	table.sort(lost, function(a, b) return a.name < b.name end)
	return {
		from = from,
		to = spec.treeVersion,
		converted = true,
		lost = lost,
		pointsBefore = pointsBefore,
		pointsAfter = countPoints(spec),
	}
end

-- Evaluate many candidate items in one slot against the current build.
-- params.reference (item text) makes deltas relative to that item instead of the equipped one,
-- which is how single affixes are valued on an otherwise blank base.
function commands.items_whatif_batch(params)
	local build = requireBuild()
	local slotName = resolveSlot(build.itemsTab, params.slot)
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life", "EnergyShield" }
	local useFullDPS = not not isValueInArray(metrics, "FullDPS")
	local carryOver = params.carryOver ~= false
	local calcFunc, base = miscCalculator(build, useFullDPS)
	local mainSkill = describeMainSkill(build)
	local triggerWarning = mainSkill and mainSkill.triggerWarning
	local reference = base
	local referenceWarnings = buildWarnings(build)
	local referenceInfo, referenceLost
	if params.reference then
		local item = parseItem(params.reference)
		local _, displaced = prepareItem(build, item, slotName, carryOver, params.characterLevel)
		referenceInfo = itemInfo(item, slotName)
		local affected, grants, _, lost = itemSwapSkills(build, item, slotName, displaced)
		referenceLost = lost
		if not referenceLost then
			reference, referenceWarnings = itemSwapOutput(build, item, slotName, displaced, calcFunc, useFullDPS, affected, grants)
		end
	end
	local results = {}
	for index, text in ipairs(params.items or {}) do
		local ok, result = pcall(function()
			local item = parseItem(text)
			local carried, displaced = prepareItem(build, item, slotName, carryOver, params.characterLevel)
			local row = {
				index = index, name = item.title or item.name, validForSlot = true,
				unsupportedLines = unparsedLines(item), carryOver = carried, displaced = displaced,
				raw = params.returnText and stripColors(item:BuildRaw()) or nil,
			}
			row.levelRequirement = (item.requirements and item.requirements.level) or 0
			if params.characterLevel and row.levelRequirement > params.characterLevel then
				error(item.baseName .. " requires level " .. row.levelRequirement)
			end
			local affected, grants, skillsLost, lost = itemSwapSkills(build, item, slotName, displaced)
			row.skillsLost = skillsLost
			if referenceLost or lost then
				row.mainSkillLost = referenceLost or lost
				return row
			end
			local output, warnings = itemSwapOutput(build, item, slotName, displaced, calcFunc, useFullDPS, affected, grants)
			row.summary = metricDeltas(reference, output, metrics)
			row.sideEffects = sideEffects(reference, output)
			row.resourceMargins = not triggerWarning and resourceMargins(output) or nil
			row.costWarnings = costWarnings(output)
			row.warnings = newWarnings(referenceWarnings, warnings)
			return row
		end)
		results[index] = ok and result or { index = index, validForSlot = false, error = tostring(result):match("^[^\n]+") }
	end
	local equipped = slotItem(build.itemsTab, slotName)
	return {
		slot = slotName,
		equipped = equipped and itemInfo(equipped, slotName) or nil,
		enemy = enemyInfo(build),
		characterLevel = build.characterLevel,
		reference = referenceInfo,
		triggerWarning = triggerWarning,
		baseResourceMargins = not triggerWarning and resourceMargins(reference) or nil,
		results = results,
	}
end

-- Configuration ---------------------------------------------------------------

local configOptions
function getConfigOptions()
	if not configOptions then
		configOptions = LoadModule("Modules/ConfigOptions")
	end
	return configOptions
end

local PLAN_DAMAGE_TYPES = { "Physical", "Fire", "Cold", "Lightning", "Chaos" }

function stageGemLevel(gem, characterLevel, supportDropLevels, lineageDropLevels)
	local effect = gem.grantedEffect
	local tier = gem.Tier or gem.tier
	local first = effect.support and 1 or (tier or 1)
	local entry = effect.levels[first]
	if not entry then
		-- Some variants do not have a level corresponding to their engraving tier.
		first = 1
		entry = effect.levels[first]
	end
	local required = entry and entry.levelRequirement or 0
	if effect.support then
		local dropLevel = gem.tags and gem.tags.lineage
			and lineageDropLevels[(gem.gameId or ""):lower()] or supportDropLevels[tostring(tier)]
		return 1, math.max(required, dropLevel or 0)
	end
	for level = gem.naturalMaxLevel or #effect.levels, first, -1 do
		local stats = effect.levels[level]
		if stats and (stats.levelRequirement or 0) <= characterLevel then
			return level, required
		end
	end
	return first, required
end

local function gemGameId(skill)
	local instance = skill and skill.activeEffect and skill.activeEffect.srcInstance
	local gem = instance and instance.gemData
	return gem and gem.gameId and gem.gameId:lower()
end

local function pickPlannedSkill(build, params)
	local skill = build.calcsTab.mainEnv.player.mainSkill
	if not params.mainGemId then return skill end
	local selectedId = gemGameId(skill)
	for _, id in ipairs(params.plannedGemIds) do
		if id == selectedId then return skill end
	end
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		if group.enabled ~= false then
			for activeIndex, active in ipairs(group.displaySkillList or {}) do
				if gemGameId(active) == params.mainGemId then
					build.mainSocketGroup = index
					group.mainActiveSkill = activeIndex
					return active
				end
			end
		end
	end
	return skill
end

local PLAN_GEAR_SLOTS = {
	"Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap", "Helmet",
	"Body Armour", "Gloves", "Boots", "Belt", "Amulet", "Ring 1", "Ring 2", "Ring 3",
}

local function equippedStageItems(build)
	local count = 0
	for _, name in ipairs(PLAN_GEAR_SLOTS) do
		local slot = build.itemsTab.slots[name]
		if slot and slot.selItemId and build.itemsTab.items[slot.selItemId] then
			count = count + 1
		end
	end
	return count
end

local function stageGearMods(build, gear)
	local config = build.configTab.configSets[build.configTab.activeConfigSetId]
	local groups = config.customModsList
	if not groups then
		groups = {}
		config.customModsList = groups
	end
	-- PoB reads legacy Custom Mods only when there are no enabled groups with text.
	local hasCustomGroup = false
	for _, group in ipairs(groups) do
		if group.enabled ~= false and group.text and group.text ~= "" then
			hasCustomGroup = true
			break
		end
	end
	if not hasCustomGroup and config.input.customMods and config.input.customMods ~= "" then
		groups[#groups + 1] = { title = "Imported custom mods", text = config.input.customMods, enabled = true }
	end
	local group = { title = "Campaign gear estimate", enabled = true, text = string.format(
		"+%d to maximum Life\n+%d to maximum Energy Shield\n+%d to Evasion Rating",
		gear.life, gear.energy_shield, gear.evasion) }
	groups[#groups + 1] = group
	return group
end

local function stageAttributeNeeds(build, output, mainGem)
	local needs, mainNeeds = {}, {}
	for _, group in ipairs(build.skillsTab.socketGroupList) do
		if group.enabled ~= false then
			for _, gem in ipairs(group.gemList) do
				if gem.enabled ~= false and gem.gemData then
					for attr, missing in pairs(gemRequirements(gem, output) or {}) do
						needs[attr] = math.max(needs[attr] or 0, missing)
						if gem == mainGem then mainNeeds[attr] = missing end
					end
				end
			end
		end
	end
	return needs, mainNeeds
end

local function resetEnemyConfig(input)
	for var in pairs(input) do
		if var:match("^enemy") or var == "presetBossSkills" or var == "conditionEnemyRareOrUnique" then
			input[var] = nil
		end
	end
end

function commands.item_stage_enemy(params)
	local build = requireBuild()
	local config = build.configTab
	resetEnemyConfig(config.input)
	for var, value in pairs(params.config) do config.input[var] = value end
	config:BuildModList()
	recalc()
	return enemyInfo(build)
end

-- Everything a campaign stage verdict needs from the build as it stands.
local function stageReport(build, mainGem, blocked)
	local output = build.calcsTab.mainOutput
	local summary = commands.summary()
	local attributeNeeds, mainAttributeNeeds = stageAttributeNeeds(build, output, mainGem)
	local extras = { "ChaosInoculation", "sharedMindOverMatter", "SpiritReserved", "ManaUnreserved" }
	local estimate = {}
	for _, kind in ipairs(PLAN_DAMAGE_TYPES) do
		extras[#extras + 1] = "Missing" .. kind .. "Resist"
		extras[#extras + 1] = kind .. "MindOverMatter"
		local key = "enemy" .. kind .. "Damage"
		estimate[kind] = tonumber(build.configTab.placeholder[key])
			or tonumber(build.configTab.varControls[key].placeholder)
	end
	local eldritchBattery = false
	for _, node in pairs(build.spec.allocNodes) do
		if node.dn == "Eldritch Battery" then eldritchBattery = true end
	end
	local mana = pick(output, SUSTAIN_KEYS)
	mana.Speed = plain(output.Speed)
	return {
		summary = summary, plannedSkill = mainGem and mainGem.nameSpec, mainSkillBlocked = blocked,
		attributeNeeds = attributeNeeds, mainAttributeNeeds = mainAttributeNeeds,
		equippedItems = equippedStageItems(build), extras = pick(output, extras), eldritchBattery = eldritchBattery,
		estimatedHit = estimate, mana = mana,
		mechanics = not blocked and summary.mainSkill and commands.main_skill_stats() or nil,
	}
end

-- The same report for a build assembled step by step after plan_stage set up its enemy and gear.
function commands.stage_report()
	local build = requireBuild()
	local skill = build.calcsTab.mainEnv.player.mainSkill
	local raw = stageReport(build, skill and skill.activeEffect and skill.activeEffect.srcInstance)
	raw.resistancesNeeded, raw.baselineApplied = {}, true
	for _, kind in ipairs({ "Fire", "Cold", "Lightning" }) do
		raw.resistancesNeeded[kind] = build.calcsTab.mainOutput["Missing" .. kind .. "Resist"] or 0
	end
	raw.monsterLife = data.monsterLifeTable[enemyInfo(build).level]
	return raw
end

function commands.plan_stage(params)
	commands.load_xml(params)
	local build = requireBuild()
	local mainSkill = pickPlannedSkill(build, params)
	local mainGem = mainSkill and mainSkill.activeEffect and mainSkill.activeEffect.srcInstance
	local blocked
	for _, group in ipairs(build.skillsTab.socketGroupList) do
		local changed = false
		for _, instance in ipairs(group.gemList) do
			local gem = instance.gemData
			if instance.enabled ~= false and gem and gem.grantedEffect and gem.grantedEffect.levels then
				local level, required = stageGemLevel(
					gem, build.characterLevel, params.supportDropLevels, params.lineageDropLevels)
				if build.characterLevel < required then
					instance.enabled = false
					if instance == mainGem then
						blocked = "requires character level " .. required
					end
				end
				instance.level = level
				changed = true
			end
		end
		if changed then
			build.skillsTab:ProcessSocketGroup(group)
		end
	end

	local input = build.configTab.input
	resetEnemyConfig(input)
	for _, quest in ipairs(build.data.questRewards or {}) do
		if quest.useConfig ~= false and quest.AreaLevel and quest.AreaLevel > build.characterLevel then
			local key = "quest" .. quest.Description .. quest.Area .. quest.Info
			if quest.Stat then
				input[key] = false
			else
				input[key] = "None"
			end
		end
	end
	for var, value in pairs(params.config) do input[var] = value end
	local equipped = equippedStageItems(build)
	local baseline = params.gear and equipped <= 1 and stageGearMods(build, params.gear)
	build.configTab:BuildModList()
	recalc()

	local output = build.calcsTab.mainOutput
	local resistancesNeeded = {}
	for _, kind in ipairs({ "Fire", "Cold", "Lightning" }) do
		local missing = output["Missing" .. kind .. "Resist"] or 0
		resistancesNeeded[kind] = missing
		if baseline and missing > 0 then
			baseline.text = baseline.text .. string.format("\n+%d%% to %s Resistance", missing, kind)
		end
	end
	if baseline then
		build.configTab:BuildModList()
		recalc()
	end
	local raw = stageReport(build, mainGem, blocked)
	raw.resistancesNeeded, raw.baselineApplied, raw.equippedItems = resistancesNeeded, not not baseline, equipped
	return raw
end

-- Add every candidate skill to the build in turn and report what it does for the main skill.
function commands.helper_scan(params)
	local build = requireBuild()
	local metric = params.metric or "CombinedDPS"
	local saved = build.mainSocketGroup
	local before = metricNumber(build.calcsTab.mainOutput, metric)
	local present, names, seen, results = {}, {}, {}, {}
	for _, group in ipairs(build.skillsTab.socketGroupList) do
		for _, gem in ipairs(group.gemList) do present[gem.nameSpec] = true end
	end
	if params.names then
		names = params.names
	else
		for _, gem in pairs(data.gems) do
			local effect = gem.grantedEffect
			local first = effect and not effect.support and not effect.hidden and effect.levels and effect.levels[gem.Tier or gem.tier or 1]
			local types = effect and effect.skillTypes or {}
			-- PoB counts every persistent skill with the Minion tag as another kind of minion, even a
			-- trigger gem. The game means Reviving Minions, so only those may be added for that count.
			local counted = types[SkillType.Minion] and types[SkillType.Persistent]
			local reviving = counted and types[SkillType.CreatesMinion] and not gem.name:find(":", 1, true)
				and (effect.description or ""):find("summon.-Reviving")
			if first and not seen[gem.name] and not present[gem.name] and (gem.Tier or gem.tier or 0) > 0
				and (not counted or reviving) and not types[SkillType.Attack] and (not params.minions or reviving)
				and (first.levelRequirement or 0) <= build.characterLevel then
				seen[gem.name] = true
				names[#names + 1] = gem.name
			end
		end
		table.sort(names)
	end
	local list = build.skillsTab.socketGroupList
	local count = #list
	local rosters = { build.spectreList or {}, build.beastList or {} }
	local sizes = { #rosters[1], #rosters[2] }
	for _, name in ipairs(names) do
		local ok, err = pcall(function()
			commands.add_socket_group({ text = name })
			local output = build.calcsTab.mainOutput
			local after = metricNumber(output, metric)
			if params.names or params.minions or after > before * 1.02 then
				local gem = list[#list].gemList[1]
				local effect = gem and gem.gemData and gem.gemData.grantedEffect
				results[#results + 1] = { name = name, before = before, after = after,
					percent = before > 0 and (after / before - 1) * 100 or nil,
					spiritUnreserved = output.SpiritUnreserved, description = effect and effect.description }
			end
		end)
		-- The new group is right after the old ones. Groups a gem grants follow it and go away with it.
		if list[count + 1] then commands.remove_socket_group({ group = count + 1 }) end
		-- Adding a spectre or companion also adds its monster to the build's list.
		for index, roster in ipairs(rosters) do
			while #roster > sizes[index] do table.remove(roster) end
		end
		if build.mainSocketGroup ~= saved then
			build.mainSocketGroup = saved
			recalc()
		end
		if not ok and params.names then error(err, 0) end
	end
	table.sort(results, function(a, b)
		if a.after ~= b.after then return a.after > b.after end
		return a.name < b.name
	end)
	return { metric = metric, tested = #names, results = results }
end

-- Spend unused passive points one route at a time on the best weighted gain per point.
-- avoid lists names and patterns for stats that must not be taken. Keystones change how a build works,
-- which the score does not see, so only keystones = true takes them.
function commands.tree_fill(params)
	local build = requireBuild()
	local spec = build.spec
	local avoided = {}
	for _, name in ipairs(params.avoid or {}) do avoided[name:lower()] = true end
	local function unwanted(node)
		if avoided[(node.dn or ""):lower()] or node.type == "Keystone" and not params.keystones then return true end
		for _, line in ipairs(node.sd or {}) do
			for _, pattern in ipairs(params.avoidStats or {}) do
				if line:lower():find(pattern) then return true end
			end
		end
		return false
	end
	local function clear(path)
		for _, step in ipairs(path) do
			if not step.alloc and unwanted(step) then return false end
		end
		return true
	end
	local weights = params.weights or { CombinedDPS = 1, TotalEHP = 0.5 }
	local metrics = {}
	for metric in pairs(weights) do metrics[#metrics + 1] = metric end
	table.sort(metrics)
	local left, maxCost = tonumber(params.points) or 0, tonumber(params.maxCost) or 6
	local deadline = os.clock() + (tonumber(params.maxSeconds) or 30)
	local index = attributeIndex(spec, params.attribute)
	local scores, picks, rounds = {}, {}, 0
	local timedOut = false
	while left > 0 do
		local calc, base = miscCalculator(build)
		local warnings, attributes, rows = costWarnings(base), {}, {}
		for _, node in pairs(spec.nodes) do
			if not node.alloc and not isStartNode(node) and node.type ~= "Mastery" and node.type ~= "Socket"
				and (params.ascendancy and node.ascendancyName or not params.ascendancy and not node.ascendancyName) then
				local path, cost = passiveRoute(spec, node)
				if path and cost > 0 and cost <= math.min(maxCost, left) and clear(path) then
					rows[#rows + 1] = { node = node, path = path, cost = cost, stale = scores[node.id] or math.huge }
				end
			end
		end
		table.sort(rows, function(a, b)
			if a.stale ~= b.stale then return a.stale > b.stale end
			return a.node.id < b.node.id
		end)
		-- Gains mostly shrink as the tree grows, so old scores are good upper bounds. Passives can also
		-- help each other, so every fifth round measures everything again.
		local full = rounds % 5 == 0
		local best
		for _, row in ipairs(rows) do
			if best and not full and row.stale * 1.15 < best.score then break end
			if best and os.clock() > deadline then timedOut = true; break end
			local ok, output = pcall(calc, pathOverride(spec, row.path, index, attributes))
			local score = 0
			if ok then
				for _, metric in ipairs(metrics) do
					local before, after = metricNumber(base, metric), metricNumber(output, metric)
					if before > 0 then score = score + weights[metric] * (after / before - 1) * 100 end
				end
				for key in pairs(costWarnings(output)) do
					if not warnings[key] then score = 0 end
				end
				if (output.SpiritUnreserved or 0) < math.min(0, base.SpiritUnreserved or 0) then score = 0 end
			end
			row.score = score / row.cost
			scores[row.node.id] = row.score
			if row.score > 1e-6 and (not best or row.score > best.score
				or (row.score == best.score and row.node.id < best.node.id)) then best = row end
		end
		rounds = rounds + 1
		if not best then
			if full and maxCost >= left then break end
			-- Nothing near helps, so look further before giving up.
			if full then maxCost = maxCost * 2 end
			rounds, scores = 0, {}
		else
			local names = {}
			for position = #best.path, 1, -1 do
				local step = best.path[position]
				if step.type == "Notable" or step.type == "Keystone" then names[#names + 1] = step.dn end
			end
			local stats, notCalculated = plain(best.node.sd), passiveDetails(best.node)
			commands.tree_alloc({ add = { tostring(best.node.id) }, attribute = params.attribute })
			left = left - best.cost
			picks[#picks + 1] = { name = best.node.dn, id = best.node.id, type = best.node.type, cost = best.cost,
				notables = names, stats = stats, notCalculated = notCalculated, gainPerPoint = best.score }
		end
		if os.clock() > deadline then timedOut = left > 0; break end
	end
	return { picks = picks, unspent = left, timedOut = timedOut, summary = commands.summary() }
end

local function optionDefault(option)
	if option.defaultState ~= nil then
		return option.defaultState
	end
	if option.list then
		local choice = option.list[option.defaultIndex or 1]
		return choice and choice.val
	end
	return nil
end

local function isNonDefault(option, value)
	if value == nil then
		return false
	end
	if option.type == "check" and value == false and optionDefault(option) == nil then
		return false
	end
	return value ~= optionDefault(option)
end

function commands.config_list(params)
	local build = requireBuild()
	local query = (params.query or ""):lower()
	local section = ""
	local results = {}
	for _, option in ipairs(getConfigOptions()) do
		if option.section then
			section = option.section
		elseif option.var then
			local label = stripColors(option.label or "")
			local text = (option.var .. " " .. label .. " " .. section):lower()
			local current = build.configTab.input[option.var]
			if text:find(query, 1, true) and (not params.setOnly or isNonDefault(option, current)) then
				local choices
				if option.list then
					choices = {}
					for _, choice in ipairs(option.list) do
						choices[#choices + 1] = { value = plain(choice.val), label = stripColors(choice.label) }
					end
				end
				results[#results + 1] = {
					var = option.var,
					type = option.type,
					label = label,
					section = section,
					value = plain(current),
					default = plain(optionDefault(option)),
					placeholder = plain(build.configTab.placeholder and build.configTab.placeholder[option.var]),
					choices = choices,
				}
			end
		end
	end
	return { options = results }
end

local function validateConfig(option, value)
	if value == "__unset__" then return end
	local kind = option.type
	if option.list then
		local choices = {}
		for _, choice in ipairs(option.list) do
			if value == choice.val then return end
			choices[#choices + 1] = tostring(choice.val)
		end
		error("Invalid choice for " .. option.var .. ". Valid values: " .. table.concat(choices, ", "))
	elseif kind == "check" and type(value) == "boolean" then
		return
	elseif kind == "text" and type(value) == "string" then
		return
	elseif type(value) == "number" then
		if kind == "float" and value >= 0 then return end
		if value % 1 == 0 and (kind == "integer" or kind == "countAllowZero" or (kind == "count" and value >= 0)) then return end
	end
	error("Invalid value for " .. option.var .. ". Expected " .. kind .. " or '__unset__'.")
end

function commands.config_set(params)
	local build = requireBuild()
	local input = build.configTab.input
	local options, names = {}, {}
	for _, option in ipairs(getConfigOptions()) do
		if option.var then
			options[option.var] = option
			names[#names + 1] = option.var
		end
	end
	for var, value in pairs(params.values or {}) do
		local option = options[var]
		if not option then
			local close = {}
			for _, name in ipairs(names) do
				if name:lower():find(var:lower():sub(1, 3), 1, true) then close[#close + 1] = name end
			end
			table.sort(close)
			local hint = #close > 0 and (" Close options: " .. table.concat(close, ", ", 1, math.min(8, #close))) or ""
			error("Unknown config option: " .. var .. "." .. hint .. " Use config_list for valid options.")
		end
		validateConfig(option, value)
	end
	local changes = {}
	local function effective(option, value)
		if value ~= nil then return value end
		local default = optionDefault(option)
		if default ~= nil then return default end
		if option.type == "check" then return false end
		local placeholder = build.configTab.placeholder or {}
		return placeholder[option.var]
	end
	for var, value in pairs(params.values or {}) do
		local old = effective(options[var], input[var])
		changes[var] = { old = old == nil and dkjson.null or plain(old) }
		if value == "__unset__" then
			input[var] = nil
		else
			input[var] = value
		end
	end
	build.configTab:BuildModList()
	recalc()
	for var, change in pairs(changes) do
		local new = effective(options[var], input[var])
		change.new = new == nil and dkjson.null or plain(new)
	end
	local summary = commands.summary()
	summary.configChanges = changes
	return summary
end

---------------------------------------------------------------------------
-- Request loop
---------------------------------------------------------------------------

respond({ id = 0, ok = true, result = { ready = true } })

for line in io.lines() do
	if line ~= "" then
		local request, _, decodeError = dkjson.decode(line)
		if not request then
			respond({ id = nil, ok = false, error = "Invalid JSON request: " .. tostring(decodeError) })
		else
			local handler = commands[request.cmd]
			if not handler then
				respond({ id = request.id, ok = false, error = "Unknown command: " .. tostring(request.cmd) })
			else
				local ok, result = xpcall(function()
					local result = handler(request.params or {})
					checkPrompt()
					return result
				end, debug.traceback)
				if ok then
					local encodedOk, encoded = pcall(dkjson.encode, { id = request.id, ok = true, result = result })
					if encodedOk then
						stdout:write(RESPONSE_PREFIX, encoded, "\n")
						stdout:flush()
					else
						respond({ id = request.id, ok = false, error = "Could not encode result: " .. tostring(encoded) })
					end
				else
					io.stderr:write(stripColors(tostring(result)), "\n")
					respond({ id = request.id, ok = false, error = stripColors(tostring(result)) })
				end
			end
		end
	end
end
