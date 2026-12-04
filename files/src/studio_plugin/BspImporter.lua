-- BspImporter (Roblox Studio plugin, tools/bsp_converter/studio_plugin): imports maps sent by bsp_converter.py.
-- bsp_converter.py installs it into Studio's Plugins folder. While the auto importer is enabled (toolbar "BSP Converter" ->
-- "BSP Importer" menu), it asks the converter on this PC (http://127.0.0.1:34873, only while a conversion is waiting) for a finished
-- map and builds it under ServerStorage.BspPackages.<map name>: the same package as dragging <map>_package.rbxmx in
-- (collision, entities, spawns, data modules; the Source engine loads it like any BspPackages map).
-- Never overwrites: if a map with that name already exists, the import is named <map>_import (existing maps keep their
-- setup: game mode, collision backend, fixes).
-- After the import (2026-12-04): the map information the converter asked for goes into <map>.Info (and the package's
-- GameMode attribute), the map's skybox faces are uploaded into <map>.Lighting.Sky, and the map is baked by default
-- (ServerStorage.SourceTools.BspBaker, the same code as Hammer > Bake: meshes + textures become real assets, uploaded
-- as the group in a group game). Progress is shown in the converter window too.
-- First import: Studio asks to allow this plugin to reach 127.0.0.1 and to edit scripts (the map's data modules).
local HttpService = game:GetService("HttpService")
local ServerStorage = game:GetService("ServerStorage")
local ChangeHistoryService = game:GetService("ChangeHistoryService")
local RunService = game:GetService("RunService")
local Selection = game:GetService("Selection")
local AssetService = game:GetService("AssetService")

if RunService:IsRunning() then
	return -- not inside play tests
end

local BASE = "http://127.0.0.1:34873"
local POLL = 2

-- Toolbar "BSP Converter" -> button "BSP Importer" opens a menu (Studio has no right-click menus for plugins):
--   Import maps                      pick <map>_package.rbxmx file(s) by hand (same placement, Sky and bake)
--   Auto importer: enabled/disabled  maps sent by bsp_converter.bat are imported automatically while enabled
local StudioService = game:GetService("StudioService")
local toolbar = plugin:CreateToolbar("BSP Converter")
local button = toolbar:CreateButton("BSP Importer", "Import converted BSP maps",
	"rbxasset://textures/AnimationEditor/icon_checkmark.png")
button.ClickableWhenViewportHidden = true
local enabled = plugin:GetSetting("BspAutoImport") ~= false

local MATERIALS = {}
for _, m in Enum.Material:GetEnumItems() do
	MATERIALS[m.Value] = m
end

local function get(path)
	local ok, res = pcall(HttpService.GetAsync, HttpService, BASE .. path, true)
	if not ok then
		return nil, res
	end
	local okJ, data = pcall(HttpService.JSONDecode, HttpService, res)
	return okJ and data or nil
end

local function post(path, body)
	pcall(HttpService.PostAsync, HttpService, BASE .. path, HttpService:JSONEncode(body))
end

local function progress(job, text)
	print("[BspImporter] " .. text)
	if job.id then
		post("/progress", { id = job.id, text = text })
	end
end

-- base64 -> buffer (skybox pixels)
local B64 = {}
for i = 1, 64 do
	B64[string.byte("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/", i)] = i - 1
end
local function unbase64(s)
	local n = #s
	local pad = (s:sub(-2) == "==" and 2) or (s:sub(-1) == "=" and 1) or 0
	local out = buffer.create(n // 4 * 3 - pad)
	local o = 0
	for i = 1, n - pad - 3, 4 do
		local a, b, c, d = string.byte(s, i, i + 3)
		local v = B64[a] * 262144 + B64[b] * 4096 + B64[c] * 64 + B64[d]
		buffer.writeu8(out, o, v // 65536)
		buffer.writeu8(out, o + 1, v // 256 % 256)
		buffer.writeu8(out, o + 2, v % 256)
		o += 3
	end
	if pad > 0 then
		local i = n - 3
		local a, b, c = string.byte(s, i, i + 2)
		local v = B64[a] * 262144 + B64[b] * 4096 + (pad == 1 and B64[c] * 64 or 0)
		buffer.writeu8(out, o, v // 65536)
		if pad == 1 then
			buffer.writeu8(out, o + 1, v // 256 % 256)
		end
	end
	return out
end

local function baker()
	local tools = ServerStorage:FindFirstChild("SourceTools")
	local module = tools and tools:FindFirstChild("BspBaker")
	if not module then
		return nil
	end
	local copy = module:Clone() -- a fresh copy: plugin VMs keep old module versions cached
	copy.Archivable = false
	copy.Parent = module.Parent
	local ok, res = pcall(require, copy)
	copy:Destroy()
	return ok and res or nil
end

-- <map>.Info + the package's GameMode attribute (Gameplay reads either)
local function applyInfo(root, info)
	if type(info) ~= "table" then
		return
	end
	local cfg = root:FindFirstChild("Info") or Instance.new("Configuration")
	cfg.Name = "Info"
	cfg.Parent = root
	for key, field in { MapName = "mapname", Author = "author", GameMode = "gamemode" } do
		local v = cfg:FindFirstChild(key) or Instance.new("StringValue")
		v.Name = key
		v.Value = tostring(info[field] or "")
		v.Parent = cfg
	end
	root:SetAttribute("GameMode", (info.gamemode and info.gamemode ~= "") and info.gamemode or nil)
end

local ROBLOX_FACE = { bk = "SkyboxBk", dn = "SkyboxDn", ft = "SkyboxFt", lf = "SkyboxLf", rt = "SkyboxRt", up = "SkyboxUp" }

-- <map>.Lighting.Sky ALWAYS exists after an import (any place, with or without a skybox), so the path never breaks.
-- With skybox faces and SourceTools.BspBaker (this game): the faces are uploaded and set on it. Otherwise it stays a
-- default Sky for the user to change (the images are in the converter's <map>\skybox folder).
local function ensureSky(root)
	local lighting = root:FindFirstChild("Lighting")
	if not lighting then
		lighting = Instance.new("Folder")
		lighting.Name = "Lighting"
		lighting.Parent = root
	end
	local sky = lighting:FindFirstChildOfClass("Sky")
	if not sky then
		sky = Instance.new("Sky")
		sky.Name = "Sky"
		sky.Parent = lighting
	end
	return sky
end

local function applySky(job, root, bake)
	local inst = ensureSky(root)
	local sky = job.sky
	if type(sky) ~= "table" or not sky.faces or #sky.faces == 0 then
		return nil
	end
	-- uploaded by the converter as the group (Decal assets): their image ids go on the Sky
	if type(sky.decals) == "table" and next(sky.decals) then
		local InsertService = game:GetService("InsertService")
		local set = 0
		for _, face in sky.faces do
			local decalId = sky.decals[face]
			if decalId then
				local image = "rbxassetid://" .. decalId
				local ok, model = pcall(InsertService.LoadAsset, InsertService, decalId)
				local decal = ok and model and model:FindFirstChildWhichIsA("Decal", true)
				if decal and decal.Texture ~= "" then
					image = decal.Texture
				end
				if model and typeof(model) == "Instance" then
					model:Destroy()
				end
				inst[ROBLOX_FACE[face]] = image
				set += 1
			end
		end
		inst.CelestialBodiesShown = false
		inst.StarCount = 0
		return ("%s (%d of 6 faces, uploaded by the converter) set on %s"):format(sky.name, set, inst:GetFullName())
	end
	if not bake then
		return "not uploaded (this place has no ServerStorage.SourceTools.BspBaker): set the faces of " .. inst:GetFullName()
	end
	for i, face in sky.faces do
		local data = get(("/sky?job=%s&face=%s"):format(job.id, face))
		assert(type(data) == "table" and data.data, "could not download skybox face " .. face)
		local size = Vector2.new(data.w, data.h)
		local img = AssetService:CreateEditableImage({ Size = size })
		img:WritePixelsBuffer(Vector2.zero, size, unbase64(data.data))
		local id, reused = bake.UploadImage(img, ("sky_%s_%s_%d"):format(sky.name, face, data.w))
		img:Destroy()
		inst[ROBLOX_FACE[face]] = "rbxassetid://" .. id
		progress(job, ("skybox face %d / %d%s"):format(i, #sky.faces, reused and " (already uploaded)" or ""))
	end
	inst.CelestialBodiesShown = false -- Source skies paint their own sun
	inst.StarCount = 0
	return ("%s (%d of 6 faces) set on %s"):format(sky.name, #sky.faces, inst:GetFullName())
end

local SIMPLE = { "Transparency", "CastShadow", "CanTouch", "CanQuery", "CanCollide", "Anchored", "Value" }

local function make(node)
	local inst = Instance.new(node.c)
	inst.Name = node.n
	local p = node.p or {}
	if p.Size then
		inst.Size = Vector3.new(p.Size[1], p.Size[2], p.Size[3])
	end
	if p.CFrame then
		inst.CFrame = CFrame.new(table.unpack(p.CFrame))
	end
	if p.Material then
		inst.Material = MATERIALS[p.Material] or Enum.Material.Plastic
	end
	for _, k in SIMPLE do
		if p[k] ~= nil then
			inst[k] = p[k]
		end
	end
	if p.Source then
		inst.Source = p.Source
	end
	for k, v in node.a or {} do
		if type(v) == "table" then
			v = Vector3.new(v[1], v[2], v[3])
		end
		inst:SetAttribute(k, v)
	end
	return inst
end

-- Places an imported map and finishes it: BspPackages (created if missing, never overwrites), Info, Sky, bake.
-- job: the converter's job ({ id, info, sky, bake }) or a manual import ({ bake = true }). Returns the result table.
local function finish(job, root, recording)
	local folder = ServerStorage:FindFirstChild("BspPackages")
	if not folder then
		folder = Instance.new("Folder")
		folder.Name = "BspPackages"
		folder.Parent = ServerStorage
	end
	local renamed = false
	if folder:FindFirstChild(root.Name) then
		local name, n = root.Name .. "_import", 1
		while folder:FindFirstChild(name) do
			n += 1
			name = root.Name .. "_import" .. n
		end
		root.Name = name
		renamed = true
	end
	progress(job, "placing the map in ServerStorage.BspPackages...")
	applyInfo(root, job.info)
	root.Parent = folder
	Selection:Set({ root })
	print(("[BspImporter] imported %s%s"):format(root:GetFullName(),
		renamed and " (a map with that name already exists: it was left alone)" or ""))
	if recording then -- one undo step for the import itself (the bake that follows uploads assets)
		ChangeHistoryService:FinishRecording(recording, Enum.FinishRecordingOperation.Commit)
	end
	local result = { id = job.id, ok = true, path = root:GetFullName(), renamed = renamed }
	progress(job, "imported as " .. root:GetFullName())
	local bake = baker()
	local okSky, sky = pcall(applySky, job, root, bake)
	result.sky = okSky and sky or ("failed: " .. tostring(sky))
	if job.bake and root:FindFirstChild("SourceVisual") then
		if not bake then
			result.bakeError = "this place has no ServerStorage.SourceTools.BspBaker"
		else
			progress(job, "baking (uploading meshes and textures; big maps take a while)...")
			local okBake, report = pcall(bake.Bake, root, function(text)
				progress(job, text)
			end)
			if okBake then
				result.baked = ("%d meshes, %d new textures (%d reused) in %.0f s"):format(
					report.meshes, report.images, report.imagesReused, report.seconds)
			else
				result.bakeError = tostring(report)
			end
		end
	end
	if result.sky then
		print("[BspImporter] skybox: " .. result.sky)
	end
	if result.baked then
		print("[BspImporter] baked: " .. result.baked)
	elseif result.bakeError then
		warn("[BspImporter] bake did not finish: " .. result.bakeError .. " (Hammer > Bake resumes it)")
	end
	print("[BspImporter] done. Save the place to keep it.")
	return result
end

local function import(job)
	print(("[BspImporter] importing %s (%d part(s))..."):format(job.name, job.chunks))
	local recording = ChangeHistoryService:TryBeginRecording("Import BSP map " .. job.name)
	local made = {}
	local ok, err = pcall(function()
		for c = 1, job.chunks do
			local list = get(("/chunk?job=%s&n=%d"):format(job.id, c))
			assert(type(list) == "table", "could not download part " .. c)
			progress(job, ("  building part %d / %d (%d instances)"):format(c, job.chunks, #list))
			for _, node in list do
				local inst = make(node)
				made[node.i] = inst
				if node.parent >= 0 then
					inst.Parent = made[node.parent]
				end
			end
			task.wait()
		end
	end)
	local root = made[0]
	if ok and root then
		post("/done", finish(job, root, recording))
	else
		if recording then
			ChangeHistoryService:FinishRecording(recording, Enum.FinishRecordingOperation.Cancel)
		end
		if root then
			root:Destroy()
		end
		warn("[BspImporter] import failed: " .. tostring(err))
		post("/done", { id = job.id, ok = false, error = tostring(err) })
	end
end

-- "Import maps": <map>_package.rbxmx file(s) picked by hand
local function load(file)
	local ok, objs = pcall(function()
		return game:GetService("SerializationService"):DeserializeInstancesAsync(buffer.fromstring(file:GetBinaryContents()))
	end)
	if ok and objs and #objs > 0 then
		return objs
	end
	local ok2, objs2 = pcall(function()
		return game:GetObjects(file:GetTemporaryId())
	end)
	if ok2 and objs2 and #objs2 > 0 then
		return objs2
	end
	return nil, tostring(objs2 or objs)
end

local function importFiles()
	local ok, files = pcall(function()
		return StudioService:PromptImportFilesAsync({ "rbxmx", "rbxm", "glb" })
	end)
	if not ok or not files or #files == 0 then
		return
	end
	-- the whole converter folder may be selected: the .glb files hold the same meshes + textures as the package's
	-- SourceVisual, which the bake below turns into real assets (plugins cannot import .glb files themselves)
	local glbs = 0
	for _, file in files do
		if file.Name:lower():match("%.glb$") then
			glbs += 1
		end
	end
	if glbs > 0 then
		print(("[BspImporter] %d .glb file(s): their meshes and textures come from the package's own data (baked below)"):format(glbs))
	end
	for _, file in files do
		if file.Name:lower():match("%.glb$") then
			continue
		end
		local objs, err = load(file)
		if not objs then
			warn(("[BspImporter] could not read %s: %s"):format(file.Name, tostring(err)))
			continue
		end
		for _, root in objs do
			finish({ bake = true }, root, ChangeHistoryService:TryBeginRecording("Import BSP map " .. root.Name))
		end
	end
end

-- the menu's actions are created ONCE (a plugin may create each action id only once); every click rebuilds the menu
-- from them, showing the enabled or the disabled auto-importer entry
local menu = plugin:CreatePluginMenu("BspImporterMenu", "BSP Importer")
local importAction = plugin:CreatePluginAction("BspImporterImport", "Import maps", "Import converted map files", "", false)
local autoOnAction = plugin:CreatePluginAction("BspImporterAutoOn", "Auto importer enabled  \u{2713}", "Turn the auto importer off", "", false)
local autoOffAction = plugin:CreatePluginAction("BspImporterAutoOff", "Auto importer disabled", "Turn the auto importer on", "", false)
button.Click:Connect(function()
	menu:Clear()
	menu:AddAction(importAction)
	menu:AddAction(enabled and autoOnAction or autoOffAction)
	local action = menu:ShowAsync()
	button:SetActive(false)
	if action == importAction then
		task.spawn(importFiles)
	elseif action == autoOnAction or action == autoOffAction then
		enabled = not enabled
		plugin:SetSetting("BspAutoImport", enabled)
		print("[BspImporter] auto importer " .. (enabled and "enabled" or "disabled"))
	end
end)

task.spawn(function()
	while true do
		task.wait(POLL)
		if enabled then
			local job = get("/job")
			if type(job) == "table" and job.id then
				import(job)
			end
		end
	end
end)
