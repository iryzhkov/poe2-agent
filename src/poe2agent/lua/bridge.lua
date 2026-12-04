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
loadGraphicsStubs()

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

dofile("Launch.lua")
runCallback("OnInit")
runCallback("OnFrame")

local dkjson = require("dkjson")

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

local function respond(obj)
	stdout:write(RESPONSE_PREFIX, dkjson.encode(obj), "\n")
	stdout:flush()
end

if __mainObject__.promptMsg then
	respond({ id = 0, ok = false, error = "PoB failed to start: " .. tostring(__mainObject__.promptMsg) })
	os.exit(1)
end

local main = __mainObject__.main

local function getBuild()
	return main.modes["BUILD"]
end

---------------------------------------------------------------------------
-- Helpers
---------------------------------------------------------------------------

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

local function recalc()
	local build = getBuild()
	build.buildFlag = true
	runCallback("OnFrame")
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

local function pick(output, keys)
	local result = {}
	for _, key in ipairs(keys) do
		local value = output[key]
		local kind = type(value)
		if kind == "number" or kind == "boolean" or kind == "string" then
			result[key] = plain(value)
		end
	end
	return result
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

local function countPoints(spec)
	local regular, ascendancy = 0, 0
	for _, node in pairs(spec.allocNodes) do
		if node.type ~= "ClassStart" and node.type ~= "AscendClassStart" then
			if node.ascendancyName then
				ascendancy = ascendancy + 1
			else
				regular = regular + 1
			end
		end
	end
	return regular, ascendancy
end

local function meetsUnlock(spec, node)
	local constraint = node.unlockConstraint
	if not constraint then return true end
	if constraint.ascendancy and constraint.ascendancy ~= spec.curAscendClassName
		and constraint.ascendancy ~= spec.curSecondaryAscendClassName then
		return false
	end
	for _, id in ipairs(constraint.nodes or {}) do
		if not spec.allocNodes[id] then return false end
	end
	return true
end

local function nodeRef(node)
	return { id = node.id, name = node.dn }
end

local function pathFromTree(node)
	local path = {}
	for index = #(node.path or {}), 1, -1 do
		path[#path + 1] = nodeRef(node.path[index])
	end
	return path
end

local function nodeInfo(spec, node, withStats)
	local info = {
		id = node.id,
		name = node.dn,
		type = node.type,
		allocated = spec.allocNodes[node.id] ~= nil,
		ascendancy = node.ascendancyName,
		pathCost = meetsUnlock(spec, node) and node.path and node.pathDist or nil,
	}
	if node.isAttribute then
		info.isAttribute = true
	end
	if withStats ~= false then
		info.stats = plain(node.sd)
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
		error("Unknown passive node: " .. tostring(ref))
	end
	return best
end

local function metricDeltas(base, output, metrics)
	local deltas = {}
	for _, metric in ipairs(metrics) do
		local before = tonumber(base[metric]) or 0
		local after = tonumber(output[metric]) or 0
		deltas[metric] = {
			before = before,
			after = after,
			delta = after - before,
			percent = before ~= 0 and (after - before) / math.abs(before) * 100 or nil,
		}
	end
	return deltas
end

-- Every scalar output whose value changed, for "what changed?" answers.
local function changedScalars(base, output)
	local changes = {}
	for key, after in pairs(output) do
		if type(key) == "string" and type(after) == "number" then
			local before = base[key]
			if type(before) == "number" and math.abs(after - before) > 1e-9 * math.max(1, math.abs(before)) then
				changes[key] = { before = plain(before), after = plain(after) }
			end
		end
	end
	return changes
end

local function miscCalculator(build, useFullDPS)
	local calcFunc, base = build.calcsTab:GetMiscCalculator()
	if useFullDPS then
		base = calcFunc({}, true)
	end
	return calcFunc, base
end

local function findGem(name)
	local wanted = tostring(name):lower()
	for _, gem in pairs(data.gems) do
		if gem.name and gem.name:lower() == wanted then
			return gem
		end
	end
	for _, gem in pairs(data.gems) do
		if gem.name and gem.name:lower():find(wanted, 1, true) then
			return gem
		end
	end
	return nil
end

local function findGrantedEffect(name)
	local gem = findGem(name)
	if gem and gem.grantedEffect then
		return gem.grantedEffect, gem
	end
	local wanted = tostring(name):lower()
	for id, effect in pairs(data.skills) do
		if id:lower() == wanted or (effect.name and effect.name:lower() == wanted) then
			return effect, nil
		end
	end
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

function commands.new_build()
	if GlobalCache and GlobalCache.cachedData then
		wipeGlobalCache()
	end
	main:SetMode("BUILD", false, "New build")
	runCallback("OnFrame")
	return commands.summary()
end

function commands.load_xml(params)
	if type(params.xml) ~= "string" or params.xml == "" then
		error("load_xml needs the build XML in params.xml")
	end
	if GlobalCache and GlobalCache.cachedData then
		wipeGlobalCache()
	end
	main:SetMode("BUILD", false, params.name or "Imported build", params.xml)
	runCallback("OnFrame")
	if main.promptMsg then
		local message = main.promptMsg
		main.promptMsg = nil
		error("PoB reported an error while loading: " .. stripColors(tostring(message)))
	end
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
	if GlobalCache and GlobalCache.cachedData then
		wipeGlobalCache()
	end
	main:SetMode("BUILD", false, params.name or character.name or "Imported character")
	runCallback("OnFrame")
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

function commands.summary()
	local build = requireBuild()
	local output = build.calcsTab.mainOutput
	local mainPoints, ascendancyPoints = countPoints(build.spec)
	return {
		character = {
			class = build.spec.curClassName,
			ascendancy = build.spec.curAscendClassName,
			level = build.characterLevel,
			passivePointsUsed = mainPoints,
			ascendancyPointsUsed = ascendancyPoints,
		},
		mainSkill = describeMainSkill(build),
		offence = pick(output, OFFENCE_KEYS),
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
	local stat = params.stat
	local env = build.calcsTab.calcsEnv or build.calcsTab.mainEnv
	local breakdown = env and env.player and env.player.breakdown
	if not breakdown then
		error("PoB has not produced breakdowns for this build")
	end
	if stat then
		return { stat = stat, breakdown = plain(breakdown[stat]) }
	end
	local keys = {}
	for key in pairs(breakdown) do
		keys[#keys + 1] = key
	end
	table.sort(keys)
	return { available = keys }
end

function commands.mod_sources(params)
	local build = requireBuild()
	local env = build.calcsTab.mainEnv
	local store, cfg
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
	local groups = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		local gems = {}
		for gemIndex, gem in ipairs(group.gemList) do
			local effect = gem.gemData and gem.gemData.grantedEffect
			gems[gemIndex] = {
				name = gem.nameSpec,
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
			activeSkills[skillIndex] = { index = skillIndex, name = effect.name, parts = parts }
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
	return { groups = groups }
end

local function selectMainSkill(build, group, activeIndex, part)
	local socketGroup = build.skillsTab.socketGroupList[group]
	if not socketGroup then
		error("No socket group " .. tostring(group))
	end
	build.mainSocketGroup = group
	if activeIndex then
		socketGroup.mainActiveSkill = activeIndex
	end
	if part then
		local skill = (socketGroup.displaySkillList or {})[socketGroup.mainActiveSkill or 1]
		if skill and skill.activeEffect.srcInstance then
			skill.activeEffect.srcInstance.skillPart = part
		end
	end
	recalc()
end

function commands.set_main_skill(params)
	local build = requireBuild()
	selectMainSkill(build, params.group, params.activeSkill, params.part)
	return commands.summary()
end

function commands.all_skills()
	local build = requireBuild()
	local originalGroup = build.mainSocketGroup
	local originalActive = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		originalActive[index] = group.mainActiveSkill
	end
	local rows = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		if group.enabled then
			for skillIndex, skill in ipairs(group.displaySkillList or {}) do
				local ok, err = pcall(selectMainSkill, build, index, skillIndex)
				local row = { group = index, activeSkill = skillIndex, name = skill.activeEffect.grantedEffect.name }
				if ok then
					row.offence = pick(build.calcsTab.mainOutput, {
						"TotalDPS", "CombinedDPS", "AverageHit", "Speed", "TotalDotDPS", "IgniteDPS",
						"BleedDPS", "PoisonDPS", "CritChance", "HitChance",
					})
				else
					row.error = tostring(err)
				end
				rows[#rows + 1] = row
			end
		end
	end
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		group.mainActiveSkill = originalActive[index]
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

local function gemInstance(spec)
	return {
		nameSpec = spec.name,
		level = tonumber(spec.level) or 20,
		quality = tonumber(spec.quality) or 0,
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
	local saved = {}
	for index, gem in ipairs(group.gemList) do
		saved[index] = gem
	end
	local savedFields = {}
	local newList = {}
	local removeSet = {}
	for _, name in ipairs(params.remove or {}) do
		removeSet[name:lower()] = true
	end
	for _, gem in ipairs(group.gemList) do
		if not removeSet[(gem.nameSpec or ""):lower()] then
			newList[#newList + 1] = gem
		end
	end
	for _, change in ipairs(params.set or {}) do
		for _, gem in ipairs(newList) do
			if (gem.nameSpec or ""):lower() == change.name:lower() then
				savedFields[gem] = { level = gem.level, quality = gem.quality, enabled = gem.enabled }
				if change.level then gem.level = change.level end
				if change.quality then gem.quality = change.quality end
				if change.enabled ~= nil then gem.enabled = change.enabled end
			end
		end
	end
	for _, spec in ipairs(params.add or {}) do
		if type(spec) == "string" then
			spec = { name = spec }
		end
		local gem = findGem(spec.name)
		if not gem then
			error("Unknown gem: " .. tostring(spec.name))
		end
		spec.name = gem.name
		newList[#newList + 1] = gemInstance(spec)
	end
	group.gemList = newList
	build.skillsTab:ProcessSocketGroup(group)
	return function()
		group.gemList = saved
		for gem, fields in pairs(savedFields) do
			gem.level, gem.quality, gem.enabled = fields.level, fields.quality, fields.enabled
		end
		build.skillsTab:ProcessSocketGroup(group)
	end
end

function commands.gem_whatif(params)
	local build = requireBuild()
	local before = scalars(build.calcsTab.mainOutput)
	local undo = changeGems(build, params)
	local ok, err = pcall(recalc)
	local after = scalars(build.calcsTab.mainOutput)
	local mainSkill = describeMainSkill(build)
	undo()
	recalc()
	if not ok then
		error(err)
	end
	return {
		mainSkillAfter = mainSkill,
		summary = metricDeltas(before, after, params.metrics or { "CombinedDPS", "TotalDPS", "AverageHit", "Speed", "ManaCost", "TotalEHP" }),
		changed = changedScalars(before, after),
	}
end

function commands.gem_apply(params)
	local build = requireBuild()
	changeGems(build, params)
	build.skillsTab:AddUndoState()
	recalc()
	return commands.summary()
end

function commands.add_socket_group(params)
	local build = requireBuild()
	local before = #build.skillsTab.socketGroupList
	-- PoB's paste format is 'Name level/quality count'. Accept 'Name level/quality' and plain 'Name'
	-- too, filling in level 20, quality 0 and count 1.
	local lines = {}
	for line in tostring(params.text or ""):gmatch("[^\r\n]+") do
		local trimmed = line:match("^%s*(.-)%s*$")
		if trimmed:match("^[ %a':]+ %d+/%d+$") then
			trimmed = trimmed .. " 1"
		elseif trimmed:match("^[%a':][ %a':]*$") and not trimmed:match("^Label") and not trimmed:match("^Slot") then
			trimmed = trimmed .. " 20/0 1"
		end
		lines[#lines + 1] = trimmed
	end
	build.skillsTab:PasteSocketGroup(table.concat(lines, "\n"))
	if #build.skillsTab.socketGroupList == before then
		error("No gems were recognised. Use one gem per line, like 'Fireball 20/20' or 'Controlled Destruction'.")
	end
	if params.makeMain then
		build.mainSocketGroup = #build.skillsTab.socketGroupList
	end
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
	if build.mainSocketGroup > #list then
		build.mainSocketGroup = math.max(1, #list)
	end
	build.skillsTab:SetDisplayGroup(nil)
	build.skillsTab:AddUndoState()
	recalc()
	return commands.skills()
end

function commands.gem_info(params)
	local effect, gem = findGrantedEffect(params.name)
	local info = grantedEffectInfo(effect, tonumber(params.level) or 20)
	if gem then
		info.gem = { name = gem.name, tags = plain(gem.tagString or gem.tags), reqStr = gem.reqStr, reqDex = gem.reqDex, reqInt = gem.reqInt, gemType = gem.gemType, tier = gem.Tier or gem.tier }
		if gem.secondaryGrantedEffect then
			info.secondary = grantedEffectInfo(gem.secondaryGrantedEffect, tonumber(params.level) or 20)
		end
	end
	return info
end

function commands.gem_search(params)
	local query = (params.query or ""):lower()
	local results = {}
	for _, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		if effect and not effect.hidden then
			local haystack = (gem.name or ""):lower() .. " " .. (effect.description or ""):lower() .. " " .. (gem.tagString or ""):lower()
			local wantSupport = params.support
			if haystack:find(query, 1, true) and (wantSupport == nil or (effect.support or false) == wantSupport) then
				results[#results + 1] = { name = gem.name, support = effect.support or false, tags = gem.tagString, description = effect.description }
			end
		end
	end
	table.sort(results, function(a, b) return a.name < b.name end)
	local limit = tonumber(params.limit) or 50
	local trimmed = {}
	for index = 1, math.min(limit, #results) do
		trimmed[index] = results[index]
	end
	return { total = #results, results = trimmed }
end

function commands.supports_for(params)
	local activeEffect
	local activeSkill
	if params.name then
		activeEffect = findGrantedEffect(params.name)
		activeSkill = fakeActiveSkill(activeEffect)
	else
		local build = requireBuild()
		activeSkill = build.calcsTab.mainEnv.player.mainSkill
		activeEffect = activeSkill.activeEffect.grantedEffect
	end
	local seen = {}
	local results = {}
	for _, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		if effect and effect.support and not effect.hidden and not seen[gem.name] then
			seen[gem.name] = true
			local ok, compatible = pcall(calcLib.canGrantedEffectSupportActiveSkill, effect, activeSkill)
			if ok and compatible then
				local row = { name = gem.name }
				if params.options then
					row.family = gem.gemFamily or gem.name
					row.tier = gem.Tier or gem.tier
					row.lineage = gem.tags and gem.tags.lineage or false
				else
					row.tags = gem.tagString
					row.description = effect.description
				end
				results[#results + 1] = row
			end
		end
	end
	table.sort(results, function(a, b) return a.name < b.name end)
	return { skill = activeEffect.name, skillTypes = typeSetNames(activeSkill.skillTypes), supports = results }
end

-- Passive tree ----------------------------------------------------------------

-- Skill properties whose change can matter even when PoB's DPS ignores it (a shorter storm, a
-- smaller area, slower movement). Changes over 5% are reported next to every tree move.
local SIDE_EFFECT_KEYS = {
	"Duration", "AreaOfEffectRadius", "AreaOfEffectRadiusMetres", "ProjectileCount", "ProjectileSpeedMod",
	"ChainMax", "PierceCount", "Cooldown", "Speed", "ManaCost", "LifeCost", "CritChance", "HitChance",
	"EffectiveMovementSpeedMod", "Life", "EnergyShield", "Mana", "Spirit", "TotalEHP",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
}

local function sideEffects(base, output)
	local effects = {}
	for _, key in ipairs(SIDE_EFFECT_KEYS) do
		local before, after = tonumber(base[key]), tonumber(output[key])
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
			met = meetsUnlock(spec, node) }
	end
	return info
end

function commands.tree_search(params)
	local build = requireBuild()
	local spec = build.spec
	local query = (params.query or ""):lower()
	local results = {}
	for _, node in pairs(spec.nodes) do
		local ownAscendancy = not node.ascendancyName or node.ascendancyName == spec.curAscendClassName
		if node.dn and ownAscendancy and node.type ~= "ClassStart" and node.type ~= "AscendClassStart" then
			local text = node.dn:lower() .. "\n" .. table.concat(node.sd or {}, "\n"):lower()
			if text:find(query, 1, true) and (not params.type or node.type == params.type) then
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
			local prefix = meetsUnlock(spec, node) and "Unlocked by " or "Requires "
			local ascendancy = node.unlockConstraint.ascendancy
			hit.unlock = prefix .. (ascendancy and (ascendancy .. ": ") or "") .. table.concat(names, ", ")
		end
		trimmed[index] = hit
	end
	return { total = #results, results = trimmed, treeVersion = spec.treeVersion }
end

function commands.tree_growth_input()
	local spec = requireBuild().spec
	local nodes = {}
	for _, node in pairs(spec.nodes) do
		if node.type ~= "OnlyImage" then
			local links = {}
			for _, other in ipairs(node.linked or {}) do
				links[#links + 1] = other.id
			end
			nodes[#nodes + 1] = {
				id = node.id, name = node.dn, gameId = node.stringId, type = node.type,
				mode = spec.allocNodes[node.id] and (node.allocMode or 0),
				ascendancy = node.ascendancyName, links = links, unlock = node.unlockConstraint,
				free = node.isFreeAllocate or node.isMultipleChoiceOption,
				choice = node.isMultipleChoiceOption, choiceParent = node.isMultipleChoice,
			}
		end
	end
	return { nodes = nodes, class = spec.curClassName, ascendancy = spec.curAscendClassName,
		secondaryAscendancy = spec.curSecondaryAscendClassName }
end

function commands.tree_suggest(params)
	local build = requireBuild()
	local spec = build.spec
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life" }
	local primary = metrics[1]
	local maxCost = tonumber(params.maxCost) or 3
	local useFullDPS = primary == "FullDPS"
	local typeFilter = {}
	for _, kind in ipairs(params.types or {}) do
		typeFilter[kind] = true
	end
	local calcFunc, base = miscCalculator(build, useFullDPS)
	local results = {}
	local evaluated = 0
	for _, node in pairs(spec.nodes) do
		local eligible = not spec.allocNodes[node.id]
			and node.path and #node.path > 0 and #node.path <= maxCost
			and node.type ~= "ClassStart" and node.type ~= "AscendClassStart" and node.type ~= "Mastery"
			and (not node.ascendancyName or (params.includeAscendancy and node.ascendancyName == spec.curAscendClassName))
			and (not next(typeFilter) or typeFilter[node.type])
		if eligible then
			local addNodes = {}
			local pathNames = {}
			for _, pathNode in ipairs(node.path) do
				addNodes[pathNode] = true
				pathNames[#pathNames + 1] = pathNode.dn
			end
			local ok, output = pcall(calcFunc, { addNodes = addNodes }, useFullDPS)
			evaluated = evaluated + 1
			if ok then
				local deltas = metricDeltas(base, output, metrics)
				local cost = #node.path
				results[#results + 1] = {
					node = nodeInfo(spec, node, true),
					cost = cost,
					path = pathNames,
					deltas = deltas,
					sideEffects = sideEffects(base, output),
					score = deltas[primary].delta / cost,
				}
			end
		end
	end
	table.sort(results, function(a, b) return a.score > b.score end)
	local limit = tonumber(params.limit) or 15
	local trimmed = {}
	for index = 1, math.min(limit, #results) do
		trimmed[index] = results[index]
	end
	return { metric = primary, evaluated = evaluated, base = pick(base, metrics), results = trimmed }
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
	if info.pathCost then info.pathFromTree = pathFromTree(node) end
	if spec.allocNodes[node.id] and node.depends then
		info.removingAlsoRemoves = {}
		for _, dependent in ipairs(node.depends) do
			if dependent ~= node then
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
	if not meetsUnlock(spec, target) or (source and not meetsUnlock(spec, source)) then
		result.reason = "An unlock prerequisite is missing."
		return result
	end
	if not source then
		if target.path or target.alloc then
			result.reachable, result.cost, result.path = true, target.pathDist or 0, pathFromTree(target)
		end
		return result
	end

	if source == target then
		local allocated = spec.allocNodes[target.id] ~= nil
		result.reachable, result.cost, result.path = true, allocated and 0 or 1, allocated and {} or { nodeRef(target) }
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
	if ok and target.path then
		result.reachable, result.cost, result.path = true, target.pathDist, pathFromTree(target)
	end
	for _, entry in ipairs(saved) do
		local node = entry[1]
		node.path, node.pathDist, node.pathRoot = entry[2], entry[3], entry[4]
	end
	if not ok then error(err) end
	return result
end

local function isStartNode(node)
	return node.type == "ClassStart" or node.type == "AscendClassStart"
end

local getConfigOptions -- defined in the Configuration section below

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
local COST_WARNINGS = { "LifeCostWarningList", "ManaCostWarningList", "ESCostWarningList", "LifePercentCostPercentCostWarningList", "ManaPercentCostPercentCostWarningList" }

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

local function costWarnings(output)
	local found = {}
	for _, key in ipairs(COST_WARNINGS) do
		if type(output[key]) == "table" and #output[key] > 0 then
			found[key] = plain(output[key])
		end
	end
	return found
end

-- Raw numbers for the sustain analysis: the build as configured, plus the same numbers with
-- Arcane Surge flipped and with each enabled buff or condition turned off, so the caller can see
-- which configuration assumptions the sustain depends on.
function commands.sustain_raw(params)
	local build = requireBuild()
	local configTab = build.configTab
	local function snapshot()
		local output = build.calcsTab.mainOutput
		local values = pick(output, SUSTAIN_KEYS)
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
		if isStartNode(dependent) or dependent.ascendancyName or (dependent.allocMode and dependent.allocMode ~= 0) then
			return nil
		end
		-- PoB's what-if removal does not take the jewel out with its socket, so never offer it.
		if socketHoldsJewel(build, dependent) then
			return nil
		end
		set[dependent] = true
		ids[#ids + 1] = dependent.id
		freed = freed + 1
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
local function pathStaysConnected(spec, path, removeSet)
	for _, pathNode in ipairs(path) do
		for _, other in ipairs(pathNode.linked or {}) do
			if spec.allocNodes[other.id] and not (removeSet and removeSet[other]) then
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

	local undo = spec:CreateUndoState()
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
			local before = tonumber(original[key]) or 0
			local after = tonumber(output[key]) or 0
			if after < before - math.abs(before) * maxLossPct / 100 - 1e-6 then
				return false
			end
		end
		return true
	end

	local moves, respecPoints, unspent, evaluated = {}, 0, 0, 0
	local ok, err = pcall(function()
		for step = 1, maxSteps do
			local calcFunc, base = miscCalculator(build, useFullDPS)
			local function eval(override)
				evaluated = evaluated + 1
				local good, output = pcall(calcFunc, override, useFullDPS)
				return good and output or nil
			end
			local basePrimary = tonumber(base[primary]) or 0

			-- Cheapest branches to give up, by primary-metric loss per point.
			local units, seenKeys = {}, {}
			if respecPoints < maxRespec then
				for _, node in pairs(spec.allocNodes) do
					local unit = removalUnit(build, node, math.min(maxFreed, maxRespec - respecPoints))
					if unit and not seenKeys[unit.key] then
						seenKeys[unit.key] = true
						local output = eval({ removeNodes = unit.set })
						if output then
							unit.loss = (basePrimary - (tonumber(output[primary]) or 0)) / unit.freed
							units[#units + 1] = unit
						end
					end
				end
				table.sort(units, function(a, b) return a.loss < b.loss end)
				for index = #units, removalPool + 1, -1 do units[index] = nil end
				local pairsLimit = math.min(#units, 6)
				for i = 1, pairsLimit do
					for j = i + 1, pairsLimit do
						local combined = unionUnits(units[i], units[j])
						if combined.freed <= maxRespec - respecPoints then
							units[#units + 1] = combined
						end
					end
				end
			end

			-- Best reachable paths, by primary-metric gain per point.
			local budget = unspent
			for _, unit in ipairs(units) do budget = math.max(budget, unit.freed + unspent) end
			local additions = {}
			for _, node in pairs(spec.nodes) do
				local cost = node.path and #node.path or 0
				if not spec.allocNodes[node.id] and cost > 0 and cost <= math.min(maxCost, budget)
					and not isStartNode(node) and node.type ~= "Mastery" and not node.ascendancyName
					and not node.isMultipleChoiceOption then
					local addSet = {}
					for _, pathNode in ipairs(node.path) do addSet[pathNode] = true end
					local output = eval({ addNodes = addSet })
					if output then
						local gain = (tonumber(output[primary]) or 0) - basePrimary
						if gain > 0 then
							additions[#additions + 1] = { node = node, set = addSet, cost = cost, gain = gain / cost }
						end
					end
				end
			end
			table.sort(additions, function(a, b) return a.gain > b.gain end)
			for index = #additions, additionPool + 1, -1 do additions[index] = nil end

			-- Evaluate the combinations together, since nodes interact.
			local best
			local function consider(unit, addition)
				local freed = unit and unit.freed or 0
				if addition.cost > freed + unspent then return end
				if unit and not pathStaysConnected(spec, addition.node.path, unit.set) then return end
				local output = eval({ addNodes = addition.set, removeNodes = unit and unit.set or nil })
				if not output or not acceptable(output) then return end
				local delta = (tonumber(output[primary]) or 0) - basePrimary
				if delta > math.abs(basePrimary) * minGainPct / 100 and (not best or delta > best.delta) then
					best = { unit = unit, addition = addition, delta = delta, output = output }
				end
			end
			for _, addition in ipairs(additions) do
				consider(nil, addition)
				for _, unit in ipairs(units) do
					consider(unit, addition)
				end
			end
			if not best then
				break
			end

			local freed = best.unit and best.unit.freed or 0
			local move = {
				step = step,
				remove = best.unit and nodeNames(best.unit.set) or {},
				add = nodeNames(best.addition.set),
				target = best.addition.node.dn,
				pointsFreed = freed,
				pointsSpent = best.addition.cost,
				deltas = metricDeltas(base, best.output, reportKeys),
				sideEffects = sideEffects(base, best.output),
			}
			if best.unit then
				for _, root in ipairs(best.unit.roots or { best.unit.root }) do
					if spec.allocNodes[root.id] then
						spec:DeallocNode(root)
					end
				end
			end
			spec:AllocNode(best.addition.node)
			recalc()
			respecPoints = respecPoints + freed
			unspent = unspent + freed - best.addition.cost
			moves[#moves + 1] = move
		end
	end)

	-- The respec plan relative to the original tree.
	local removed, added = {}, {}
	for id, node in pairs(originalAlloc) do
		if not spec.allocNodes[id] then removed[#removed + 1] = { id = id, name = node.dn } end
	end
	for id, node in pairs(spec.allocNodes) do
		if not originalAlloc[id] then added[#added + 1] = { id = id, name = node.dn } end
	end
	local _, final = miscCalculator(build, useFullDPS)
	local result = {
		metric = primary,
		guarded = { unpack(metrics, 2) },
		sustainGuard = guardSustain and "no new cost warnings; no resource may drain faster than in the starting tree" or "off",
		resourceMargins = { before = originalMargins, after = resourceMargins(final) },
		maxLossPct = maxLossPct,
		moves = moves,
		plan = { remove = removed, add = added, pointsRefunded = #removed, unspentPoints = unspent },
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
		spec:RestoreUndoState(undo)
		spec:BuildAllDependsAndPaths()
		recalc()
	else
		spec:AddUndoState()
	end
	return result
end

function commands.tree_whatif(params)
	local build = requireBuild()
	local spec = build.spec
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life" }
	local calcFunc, base = miscCalculator(build, metrics[1] == "FullDPS")
	local addNodes, removeNodes = {}, {}
	local hasAdd, hasRemove = false, false
	for _, ref in ipairs(params.add or {}) do
		local node = findNode(spec, ref)
		for _, pathNode in ipairs(node.path or { node }) do
			addNodes[pathNode] = true
			hasAdd = true
		end
	end
	for _, ref in ipairs(params.remove or {}) do
		local node = findNode(spec, ref)
		removeNodes[node] = true
		for _, dependent in ipairs(node.depends or {}) do
			removeNodes[dependent] = true
		end
		hasRemove = true
	end
	local output = calcFunc({ addNodes = hasAdd and addNodes or nil, removeNodes = hasRemove and removeNodes or nil }, metrics[1] == "FullDPS")
	local added, removed = {}, {}
	for node in pairs(addNodes) do added[#added + 1] = node.dn end
	for node in pairs(removeNodes) do removed[#removed + 1] = node.dn end
	return {
		addedNodes = added,
		removedNodes = removed,
		summary = metricDeltas(base, output, metrics),
		changed = changedScalars(base, output),
	}
end

function commands.tree_alloc(params)
	local build = requireBuild()
	local spec = build.spec
	for _, ref in ipairs(params.add or {}) do
		local node = findNode(spec, ref)
		if not spec.allocNodes[node.id] then
			if not node.path then
				error("Node " .. tostring(node.dn) .. " cannot be connected to the tree")
			end
			spec:AllocNode(node)
		end
	end
	for _, ref in ipairs(params.remove or {}) do
		local node = findNode(spec, ref)
		if spec.allocNodes[node.id] then
			spec:DeallocNode(node)
		end
	end
	spec:AddUndoState()
	recalc()
	return commands.summary()
end

-- Items -----------------------------------------------------------------------

-- Current PoB builds items with new("Item"):Item(raw, ...); releases before about 0.22 passed the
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
	item:NormaliseQuality()
	item:BuildModList()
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

function commands.parse_item(params)
	local item = parseItem(params.text)
	local info = itemInfo(item, item:GetPrimarySlot())
	info.modLines = {}
	for _, listName in ipairs({ "enchantModLines", "runeModLines", "implicitModLines", "explicitModLines" }) do
		for _, modLine in ipairs(item[listName] or {}) do
			info.modLines[#info.modLines + 1] = { kind = listName:gsub("ModLines", ""), line = stripColors(modLine.line), understood = not modLine.extra }
		end
	end
	return info
end

function commands.item_whatif(params)
	local build = requireBuild()
	local item = parseItem(params.text)
	local slotName = params.slot or item:GetPrimarySlot()
	if not build.itemsTab.slots[slotName] then
		error("Unknown item slot: " .. tostring(slotName))
	end
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life", "EnergyShield" }
	local useFullDPS = metrics[1] == "FullDPS"
	local calcFunc, base = miscCalculator(build, useFullDPS)
	local output = calcFunc({ repSlotName = slotName, repItem = item }, useFullDPS)
	return {
		slot = slotName,
		item = itemInfo(item, slotName),
		summary = metricDeltas(base, output, metrics),
		changed = changedScalars(base, output),
	}
end

function commands.equip_item(params)
	local build = requireBuild()
	local itemsTab = build.itemsTab
	itemsTab:CreateDisplayItemFromRaw(params.text, true)
	local item = itemsTab.displayItem
	if not item or not item.base then
		error("PoB could not recognise the item base")
	end
	local slotName = params.slot or item:GetPrimarySlot()
	local slot = itemsTab.slots[slotName]
	if not slot then
		error("Unknown item slot: " .. tostring(slotName))
	end
	itemsTab:AddDisplayItem(true)
	slot:SetSelItemId(item.id)
	itemsTab:PopulateSlots()
	itemsTab:AddUndoState()
	recalc()
	return { equipped = itemInfo(item, slotName), summary = commands.summary() }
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
						slot = item:GetPrimarySlot(),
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

	local postActRewards = {}
	for _, reward in ipairs(build.data.questRewards or {}) do
		if reward.Act > 4 and reward.questPoints and reward.AreaLevel then
			postActRewards[#postActRewards + 1] = {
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
		postActRewards = postActRewards,
	}
end

-- Data versions -----------------------------------------------------------------

-- Gems, the latest passive tree's notables and keystones, and uniques, for comparing two PoB
-- versions. Needs no build.
function commands.data_catalog()
	local gems = {}
	for _, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		if effect and not effect.hidden and gem.name and not gems[gem.name] then
			local info = grantedEffectInfo(effect, 20)
			gems[gem.name] = {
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
	local slotName = params.slot
	if not slotName or not build.itemsTab.slots[slotName] then
		error("Unknown item slot: " .. tostring(slotName))
	end
	local metrics = params.metrics or { "CombinedDPS", "TotalEHP", "Life", "EnergyShield" }
	local useFullDPS = metrics[1] == "FullDPS"
	local calcFunc, base = miscCalculator(build, useFullDPS)
	local reference = base
	local referenceInfo
	if params.reference then
		local ok, item = pcall(parseItem, params.reference)
		if not ok then
			error("Reference item: " .. tostring(item))
		end
		reference = calcFunc({ repSlotName = slotName, repItem = item }, useFullDPS)
		referenceInfo = itemInfo(item, slotName)
	end
	local results = {}
	for index, text in ipairs(params.items or {}) do
		local ok, item = pcall(parseItem, text)
		if not ok then
			results[index] = { index = index, error = tostring(item) }
		else
			local valid = build.itemsTab:IsItemValidForSlot(item, slotName)
			local output = calcFunc({ repSlotName = slotName, repItem = item }, useFullDPS)
			results[index] = {
				index = index,
				name = item.title or item.name,
				validForSlot = valid and true or false,
				unsupportedLines = unparsedLines(item),
				summary = metricDeltas(reference, output, metrics),
				sideEffects = sideEffects(reference, output),
				resourceMargins = resourceMargins(output),
				costWarnings = costWarnings(output),
			}
		end
	end
	local equipped = build.itemsTab.slots[slotName].selItemId
	equipped = equipped and equipped ~= 0 and build.itemsTab.items[equipped]
	return {
		slot = slotName,
		equipped = equipped and itemInfo(equipped, slotName) or nil,
		reference = referenceInfo,
		baseResourceMargins = resourceMargins(reference),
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

local function stageGemLevel(gem, characterLevel, supportDropLevels, lineageDropLevels)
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
					for _, attr in ipairs({ "Str", "Dex", "Int" }) do
						local missing = math.ceil((gem["req" .. attr] or 0) - (output[attr] or 0))
						if missing > 0 then
							needs[attr] = math.max(needs[attr] or 0, missing)
							if gem == mainGem then mainNeeds[attr] = missing end
						end
					end
				end
			end
		end
	end
	return needs, mainNeeds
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
	for var in pairs(input) do
		if var:match("^enemy") or var == "presetBossSkills" or var == "conditionEnemyRareOrUnique" then
			input[var] = nil
		end
	end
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
		output = build.calcsTab.mainOutput
	end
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
	return {
		summary = summary, plannedSkill = mainGem and mainGem.nameSpec, mainSkillBlocked = blocked,
		attributeNeeds = attributeNeeds, mainAttributeNeeds = mainAttributeNeeds,
		resistancesNeeded = resistancesNeeded, baselineApplied = not not baseline, equippedItems = equipped,
		extras = pick(output, extras), eldritchBattery = eldritchBattery,
		estimatedHit = estimate, mana = mana,
		mechanics = not blocked and summary.mainSkill and commands.main_skill_stats() or nil,
	}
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

function commands.config_set(params)
	local build = requireBuild()
	for var, value in pairs(params.values or {}) do
		if value == "__unset__" then
			build.configTab.input[var] = nil
		else
			build.configTab.input[var] = value
		end
	end
	build.configTab:BuildModList()
	recalc()
	return commands.summary()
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
					return handler(request.params or {})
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
					respond({ id = request.id, ok = false, error = stripColors(tostring(result)) })
				end
			end
		end
	end
end
