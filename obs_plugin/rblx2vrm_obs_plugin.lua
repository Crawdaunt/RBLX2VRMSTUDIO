-- RBLX2VRM Studio — Native OBS Studio VTuber Plugin (LuaJIT / obslua)
-- Features:
--   1. Auto-starts the local RBLX2VRM Python server silently when OBS opens (0 tokens, no console popup!)
--   2. Auto-refreshes "RBLX2VRM Avatar" Browser Source the moment the server comes online (never stuck blank!)
--   3. Syncs OBS Microphone (Mic/Aux / Audio Input Capture) selection, mute state, and volume fader
--   4. Registers Alt+1..Alt+0 native OBS expression & pose hotkeys

obs = obslua

local server_url = "http://127.0.0.1:8765"
local target_scene_name = ""
local source_name = "RBLX2VRM Avatar"
local source_width = 900
local source_height = 900
local auto_apply_on_load = true
local auto_start_backend = true

-- Dynamically resolve project root (parent of obs_plugin/) and Python executable without hardcoded usernames
local function resolve_project_dir()
    local sp = script_path()
    if sp == nil or sp == "" then return "." end
    sp = string.gsub(sp, "[/\\]+$", "")
    local parent = string.match(sp, "^(.*)[/\\][^/\\]+$")
    return parent or sp
end

local function file_exists(p)
    if p == nil or p == "" then return false end
    local f = io.open(p, "rb")
    if f ~= nil then
        f:close()
        return true
    end
    return false
end

local function resolve_python_exe(proj_dir)
    local venv_py = proj_dir .. [[\.venv\Scripts\python.exe]]
    if file_exists(venv_py) then return venv_py end

    local local_app = os.getenv("LOCALAPPDATA") or ""
    if local_app ~= "" then
        for _, ver in ipairs({ "Python312", "Python311", "Python310", "Python39" }) do
            local candidate = local_app .. [[\Programs\Python\]] .. ver .. [[\python.exe]]
            if file_exists(candidate) then
                return candidate
            end
        end
    end
    return "python"
end

-- Setup WinINet + Kernel32 FFI on Windows for silent localhost HTTP & background server auto-start
local has_wininet = false
local has_kernel32 = false
local has_shell32 = false
local wininet = nil
local kernel32 = nil
local shell32 = nil
local ffi_ok, ffi = pcall(require, "ffi")

if ffi_ok and ffi.os == "Windows" then
    pcall(function()
        ffi.cdef[[
            typedef void* HINTERNET;
            typedef void* HANDLE;
            typedef void* LPVOID;
            typedef unsigned long DWORD;
            typedef unsigned short WORD;
            typedef uintptr_t DWORD_PTR;
            typedef int BOOL;
            typedef const char* LPCSTR;
            typedef char* LPSTR;
            typedef unsigned char* LPBYTE;

            HINTERNET InternetOpenA(
                LPCSTR lpszAgent,
                DWORD dwAccessType,
                LPCSTR lpszProxy,
                LPCSTR lpszProxyBypass,
                DWORD dwFlags
            );
            HINTERNET InternetOpenUrlA(
                HINTERNET hInternet,
                LPCSTR lpszUrl,
                LPCSTR lpszHeaders,
                DWORD dwHeadersLength,
                DWORD dwFlags,
                DWORD_PTR dwContext
            );
            BOOL InternetReadFile(
                HINTERNET hFile,
                LPVOID lpBuffer,
                DWORD dwNumberOfBytesToRead,
                DWORD* lpdwNumberOfBytesRead
            );
            BOOL InternetCloseHandle(HINTERNET hInternet);

            typedef struct {
                DWORD  cb;
                LPSTR  lpReserved;
                LPSTR  lpDesktop;
                LPSTR  lpTitle;
                DWORD  dwX;
                DWORD  dwY;
                DWORD  dwXSize;
                DWORD  dwYSize;
                DWORD  dwXCountChars;
                DWORD  dwYCountChars;
                DWORD  dwFillAttribute;
                DWORD  dwFlags;
                WORD   wShowWindow;
                WORD   cbReserved2;
                LPBYTE lpReserved2;
                HANDLE hStdInput;
                HANDLE hStdOutput;
                HANDLE hStdError;
            } STARTUPINFOA;

            typedef struct {
                HANDLE hProcess;
                HANDLE hThread;
                DWORD  dwProcessId;
                DWORD  dwThreadId;
            } PROCESS_INFORMATION;

            BOOL CreateProcessA(
                LPCSTR lpApplicationName,
                LPSTR lpCommandLine,
                LPVOID lpProcessAttributes,
                LPVOID lpThreadAttributes,
                BOOL bInheritHandles,
                DWORD dwCreationFlags,
                LPVOID lpEnvironment,
                LPCSTR lpCurrentDirectory,
                STARTUPINFOA* lpStartupInfo,
                PROCESS_INFORMATION* lpProcessInformation
            );
            BOOL CloseHandle(HANDLE hObject);
            HANDLE ShellExecuteA(
                HANDLE hwnd,
                LPCSTR lpOperation,
                LPCSTR lpFile,
                LPCSTR lpParameters,
                LPCSTR lpDirectory,
                int nShowCmd
            );
        ]]
        wininet = ffi.load("wininet")
        has_wininet = (wininet ~= nil)
        kernel32 = ffi.load("kernel32")
        has_kernel32 = (kernel32 ~= nil)
        shell32 = ffi.load("shell32")
        has_shell32 = (shell32 ~= nil)
    end)
end

local INTERNET_OPEN_TYPE_DIRECT = 1
local INTERNET_FLAG_RELOAD = 0x80000000
local INTERNET_FLAG_NO_CACHE_WRITE = 0x04000000
local CREATE_NO_WINDOW = 0x08000000

-- Perform silent HTTP GET; returns true if server responded, false if unreachable
local function http_get_silent(path)
    local url = server_url .. path
    if has_wininet then
        local h_inet = wininet.InternetOpenA("RBLX2VRM-OBS/1.3", INTERNET_OPEN_TYPE_DIRECT, nil, nil, 0)
        if h_inet ~= nil then
            local flags = INTERNET_FLAG_RELOAD + INTERNET_FLAG_NO_CACHE_WRITE
            local h_url = wininet.InternetOpenUrlA(h_inet, url, nil, 0, flags, 0)
            if h_url ~= nil then
                local drain_buf = ffi.new("char[512]")
                local bytes_read = ffi.new("DWORD[1]")
                wininet.InternetReadFile(h_url, drain_buf, 512, bytes_read)
                wininet.InternetCloseHandle(h_url)
                wininet.InternetCloseHandle(h_inet)
                return true
            end
            wininet.InternetCloseHandle(h_inet)
        end
        return false
    else
        os.execute('curl -s -m 1 "' .. url .. '" >/dev/null 2>&1 &')
        return true
    end
end

-- Silently spawn the local RBLX2VRM Python backend without any cmd.exe popup
local last_spawn_attempt = 0

local function spawn_backend_silently()
    local now = os.time()
    if now - last_spawn_attempt < 10 then
        return
    end
    last_spawn_attempt = now

    if has_kernel32 and ffi_ok then
        local proj_dir = string.gsub(resolve_project_dir(), "/", "\\")
        local py_exe = resolve_python_exe(proj_dir)
        local cmd_str = string.format(
            '"%s" -m uvicorn app.server:app --host 127.0.0.1 --port 8765',
            py_exe
        )
        local cmd_buf = ffi.new("char[?]", #cmd_str + 1, cmd_str)
        local si = ffi.new("STARTUPINFOA")
        si.cb = ffi.sizeof("STARTUPINFOA")
        local pi = ffi.new("PROCESS_INFORMATION")

        local ok = kernel32.CreateProcessA(
            nil,
            cmd_buf,
            nil,
            nil,
            0,
            CREATE_NO_WINDOW,
            nil,
            proj_dir,
            si,
            pi
        )
        if ok ~= 0 then
            kernel32.CloseHandle(pi.hProcess)
            kernel32.CloseHandle(pi.hThread)
            obs.script_log(obs.LOG_INFO, "[RBLX2VRM] Auto-started local RBLX2VRM server in background.")
        end
    end
end

-- Programmatically click "Refresh cache of current page" on RBLX2VRM Avatar Browser Source
local function refresh_avatar_browser_source()
    local src = obs.obs_get_source_by_name(source_name)
    if src == nil then
        return false
    end

    local refreshed = false
    local props = obs.obs_source_properties(src)
    if props ~= nil then
        local prop = obs.obs_properties_get(props, "refreshnocache")
        if prop ~= nil then
            obs.obs_property_button_clicked(prop, src)
            refreshed = true
        end
        obs.obs_properties_destroy(props)
    end

    if not refreshed then
        local settings = obs.obs_source_get_settings(src)
        if settings ~= nil then
            obs.obs_data_set_string(settings, "url", server_url .. "/obs?t=" .. tostring(os.time()))
            obs.obs_source_update(src, settings)
            obs.obs_data_release(settings)
            refreshed = true
        end
    end

    obs.obs_source_release(src)
    if refreshed then
        obs.script_log(obs.LOG_INFO, "[RBLX2VRM] Refreshed '" .. source_name .. "' Browser Source.")
    end
    return refreshed
end

-- All bindable actions registered into OBS -> Settings -> Hotkeys (with default Alt+1..Alt+0 bindings)
local HOTKEY_DEFS = {
    { id = "rblx2vrm_expr_neutral",   label = "RBLX2VRM: Expression - Neutral (:3)",   def_key = "OBS_KEY_1", query = "/api/obs/trigger?expression=neutral&toggle=false&source=obs_lua" },
    { id = "rblx2vrm_expr_joy",       label = "RBLX2VRM: Expression - Joy (^w^)",      def_key = "OBS_KEY_2", query = "/api/obs/trigger?expression=joy&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_fun",       label = "RBLX2VRM: Expression - Fun (Blep :3)",  def_key = "OBS_KEY_3", query = "/api/obs/trigger?expression=fun&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_angry",     label = "RBLX2VRM: Expression - Angry (>:3)",    def_key = "OBS_KEY_4", query = "/api/obs/trigger?expression=angry&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_sorrow",    label = "RBLX2VRM: Expression - Sorrow (;_;)",   def_key = "OBS_KEY_5", query = "/api/obs/trigger?expression=sorrow&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_wink_l",    label = "RBLX2VRM: Expression - Wink Left",      def_key = "OBS_KEY_6", query = "/api/obs/trigger?expression=wink_l&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_wink_r",    label = "RBLX2VRM: Expression - Wink Right",     def_key = "OBS_KEY_7", query = "/api/obs/trigger?expression=wink_r&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_surprised", label = "RBLX2VRM: Expression - Surprised (:o)", def_key = "OBS_KEY_8", query = "/api/obs/trigger?expression=surprised&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_blink",     label = "RBLX2VRM: Expression - Eyes Closed",    def_key = nil,         query = "/api/obs/trigger?expression=blink&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_mouth_a",   label = "RBLX2VRM: Expression - Mouth A",        def_key = nil,         query = "/api/obs/trigger?expression=mouth_a&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_mouth_i",   label = "RBLX2VRM: Expression - Mouth I",        def_key = nil,         query = "/api/obs/trigger?expression=mouth_i&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_mouth_u",   label = "RBLX2VRM: Expression - Mouth U",        def_key = nil,         query = "/api/obs/trigger?expression=mouth_u&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_expr_mouth_e",   label = "RBLX2VRM: Expression - Mouth E",        def_key = nil,         query = "/api/obs/trigger?expression=mouth_e&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_pose_apose",     label = "RBLX2VRM: Pose - VTuber Idle (A-Pose)", def_key = nil,         query = "/api/obs/trigger?pose=apose&toggle=false&source=obs_lua" },
    { id = "rblx2vrm_pose_wave",       label = "RBLX2VRM: Pose - Wave Hello",           def_key = "OBS_KEY_9", query = "/api/obs/trigger?pose=wave&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_pose_bounce",     label = "RBLX2VRM: Pose - Happy Bounce",         def_key = "OBS_KEY_0", query = "/api/obs/trigger?pose=bounce&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_pose_bongo",      label = "RBLX2VRM: Pose - Bongo Gamer (Mouse+Keys)", def_key = nil,       query = "/api/obs/trigger?pose=bongo&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_pose_bongo_peek", label = "RBLX2VRM: Pose - Bongo Peek (:3)",       def_key = nil,       query = "/api/obs/trigger?pose=bongo_peek&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_pose_bongo_hype", label = "RBLX2VRM: Pose - Bongo Dual-Tap",        def_key = nil,       query = "/api/obs/trigger?pose=bongo_hype&toggle=true&source=obs_lua" },
    { id = "rblx2vrm_pose_tpose",      label = "RBLX2VRM: Pose - T-Pose (Rest)",        def_key = nil,         query = "/api/obs/trigger?pose=tpose&toggle=true&source=obs_lua" },
}

local hotkey_ids = {}

-- Default placement only when creating a brand-new scene item (preserves user's custom move/resize!)
local function position_scene_item(scene_item)
    if scene_item == nil then return end
    local pos = obs.vec2()
    pos.x = 1360.0
    pos.y = 540.0
    obs.obs_sceneitem_set_pos(scene_item, pos)

    local scale = obs.vec2()
    scale.x = 0.60
    scale.y = 0.60
    obs.obs_sceneitem_set_scale(scene_item, scale)
    obs.obs_sceneitem_set_visible(scene_item, true)
    obs.obs_sceneitem_set_order(scene_item, obs.OBS_ORDER_MOVE_TOP)
end

local function apply_to_target_scene(switch_scene)
    local scene_source = nil
    if target_scene_name ~= nil and target_scene_name ~= "" then
        scene_source = obs.obs_get_source_by_name(target_scene_name)
    end
    if scene_source == nil then
        scene_source = obs.obs_frontend_get_current_scene()
    end
    if scene_source == nil then
        return false
    end

    local scene = obs.obs_scene_from_source(scene_source)
    if scene == nil then
        obs.obs_source_release(scene_source)
        return false
    end

    local b_settings = obs.obs_data_create()
    obs.obs_data_set_string(b_settings, "url", server_url .. "/obs")
    obs.obs_data_set_int(b_settings, "width", source_width)
    obs.obs_data_set_int(b_settings, "height", source_height)
    obs.obs_data_set_bool(b_settings, "fps_custom", true)
    obs.obs_data_set_int(b_settings, "fps", 60)
    obs.obs_data_set_bool(b_settings, "shutdown", false)
    obs.obs_data_set_bool(b_settings, "restart_when_active", false)
    obs.obs_data_set_string(
        b_settings,
        "css",
        "html, body { background-color: rgba(0, 0, 0, 0) !important; margin: 0px auto; overflow: hidden; }"
    )

    local existing = obs.obs_get_source_by_name(source_name)
    if existing ~= nil then
        obs.obs_source_update(existing, b_settings)
        local scene_item = obs.obs_scene_find_source(scene, source_name)
        if scene_item == nil then
            local new_item = obs.obs_scene_add(scene, existing)
            position_scene_item(new_item)
        end
        obs.obs_source_release(existing)
    else
        local created = obs.obs_source_create("browser_source", source_name, b_settings, nil)
        if created ~= nil then
            local new_item = obs.obs_scene_add(scene, created)
            position_scene_item(new_item)
            obs.obs_source_release(created)
        end
    end

    if switch_scene then
        obs.obs_frontend_set_current_scene(scene_source)
    end

    obs.obs_data_release(b_settings)
    obs.obs_source_release(scene_source)
    refresh_avatar_browser_source()
    return true
end

local function on_apply_button(props, prop)
    apply_to_target_scene(true)
    return true
end

local function on_refresh_button(props, prop)
    refresh_avatar_browser_source()
    return true
end

local function on_test_joy(props, prop)
    http_get_silent("/api/obs/trigger?expression=joy&toggle=false&source=obs_lua")
    return true
end

local function on_test_neutral(props, prop)
    http_get_silent("/api/obs/trigger?expression=neutral&toggle=false&source=obs_lua")
    return true
end

local function on_open_dock(props, prop)
    local dock_url = server_url .. "/dock"
    if has_shell32 then
        shell32.ShellExecuteA(nil, "open", dock_url, nil, nil, 1)
    else
        os.execute('start "" "' .. dock_url .. '"')
    end
    return true
end

local function on_pause_global_hk(props, prop)
    http_get_silent("/api/obs/pause_hotkeys?seconds=30")
    obs.script_log(obs.LOG_INFO, "[RBLX2VRM] Paused Win32 global hotkeys for 30s so OBS Settings -> Hotkeys can capture keys.")
    return true
end

-- Watchdog: auto-start backend if offline, auto-refresh Browser Source on connect, and sync OBS Mic state
local server_was_online = false
local last_mic_sync_sig = ""

local function url_encode(str)
    if str == nil then return "" end
    str = string.gsub(str, "([^%w%-_%.%~])", function(c)
        return string.format("%%%02X", string.byte(c))
    end)
    return str
end

local function resolve_source_device_label(src)
    local settings = obs.obs_source_get_settings(src)
    if settings == nil then return "" end
    local dev_id = obs.obs_data_get_string(settings, "device_id")
    obs.obs_data_release(settings)
    if dev_id == nil or dev_id == "" or dev_id == "default" then
        return ""
    end
    local props = obs.obs_source_properties(src)
    if props == nil then return "" end
    local label = ""
    local prop = obs.obs_properties_get(props, "device_id")
    if prop ~= nil then
        local count = obs.obs_property_list_item_count(prop)
        for i = 0, count - 1 do
            local val = obs.obs_property_list_item_string(prop, i)
            if val == dev_id then
                label = obs.obs_property_list_item_name(prop, i) or ""
                break
            end
        end
    end
    obs.obs_properties_destroy(props)
    return label
end

local function watchdog_and_mic_tick()
    local is_online = http_get_silent("/api/health")
    if not is_online then
        server_was_online = false
        last_mic_sync_sig = ""
        if auto_start_backend then
            spawn_backend_silently()
        end
        return
    end

    if not server_was_online then
        server_was_online = true
        refresh_avatar_browser_source()
    end

    -- Sync active OBS Microphone mute, volume, and selected device name
    local candidates = { "Mic/Aux", "Audio Input Capture", "Mic/Aux 2" }
    local chosen = nil
    for _, cname in ipairs(candidates) do
        local s = obs.obs_get_source_by_name(cname)
        if s ~= nil then
            if obs.obs_source_active(s) or chosen == nil then
                if chosen ~= nil then obs.obs_source_release(chosen) end
                chosen = s
                if not obs.obs_source_muted(s) and obs.obs_source_active(s) then
                    break
                end
            else
                obs.obs_source_release(s)
            end
        end
    end
    if chosen == nil then return end

    local muted = obs.obs_source_muted(chosen)
    local vol = obs.obs_source_get_volume(chosen)
    local dev_label = resolve_source_device_label(chosen)
    obs.obs_source_release(chosen)

    local sig = string.format("%s|%s|%.2f", tostring(muted), dev_label, vol)
    if sig ~= last_mic_sync_sig then
        last_mic_sync_sig = sig
        local q = string.format(
            "/api/obs/sync_mic?muted=%s&volume=%.2f&mic_name=%s",
            muted and "true" or "false",
            vol,
            url_encode(dev_label)
        )
        http_get_silent(q)
    end
end

local function on_frontend_event(event)
    if event == obs.OBS_FRONTEND_EVENT_FINISHED_LOADING then
        if auto_apply_on_load then
            apply_to_target_scene(false)
        end
        watchdog_and_mic_tick()
    end
end

function script_description()
    return [[
<h3>RBLX2VRM Studio — OBS VTuber Plugin (Auto-Start Enabled)</h3>
<p>Automatically starts the local RBLX2VRM server when OBS opens, refreshes your <b>RBLX2VRM Avatar</b> overlay so it never loads blank, syncs your OBS mic, and provides <code>Alt+1..Alt+0</code> hotkeys.</p>
]]
end

function script_defaults(settings)
    obs.obs_data_set_default_string(settings, "server_url", "http://127.0.0.1:8765")
    obs.obs_data_set_default_string(settings, "target_scene_name", "")
    obs.obs_data_set_default_string(settings, "source_name", "RBLX2VRM Avatar")
    obs.obs_data_set_default_int(settings, "source_width", 900)
    obs.obs_data_set_default_int(settings, "source_height", 900)
    obs.obs_data_set_default_bool(settings, "auto_apply_on_load", true)
    obs.obs_data_set_default_bool(settings, "auto_start_backend", true)
end

function script_update(settings)
    local url = obs.obs_data_get_string(settings, "server_url")
    if url ~= nil and url ~= "" then
        url = string.gsub(url, "%?.*$", "")
        url = string.gsub(url, "/+$", "")
        url = string.gsub(url, "/obs$", "")
        url = string.gsub(url, "/dock$", "")
        url = string.gsub(url, "/+$", "")
        server_url = url
    end
    local tscene = obs.obs_data_get_string(settings, "target_scene_name")
    if tscene ~= nil and tscene ~= "" then
        target_scene_name = tscene
    end
    local sname = obs.obs_data_get_string(settings, "source_name")
    if sname ~= nil and sname ~= "" then
        source_name = sname
    end
    source_width = obs.obs_data_get_int(settings, "source_width")
    source_height = obs.obs_data_get_int(settings, "source_height")
    auto_apply_on_load = obs.obs_data_get_bool(settings, "auto_apply_on_load")
    auto_start_backend = obs.obs_data_get_bool(settings, "auto_start_backend")
end

function script_properties()
    local props = obs.obs_properties_create()
    obs.obs_properties_add_text(props, "server_url", "RBLX2VRM Server URL", obs.OBS_TEXT_DEFAULT)
    obs.obs_properties_add_text(props, "target_scene_name", "Target OBS Scene", obs.OBS_TEXT_DEFAULT)
    obs.obs_properties_add_text(props, "source_name", "Browser Source Name", obs.OBS_TEXT_DEFAULT)
    obs.obs_properties_add_int(props, "source_width", "Overlay Width (px)", 320, 3840, 10)
    obs.obs_properties_add_int(props, "source_height", "Overlay Height (px)", 320, 2160, 10)
    obs.obs_properties_add_bool(props, "auto_start_backend", "Auto-Start Local Server When OBS Opens")
    obs.obs_properties_add_bool(props, "auto_apply_on_load", "Auto-Attach to Target Scene on Startup")
    obs.obs_properties_add_button(props, "btn_refresh_source", "Refresh Avatar Overlay Now", on_refresh_button)
    obs.obs_properties_add_button(
        props,
        "btn_add_source",
        "Apply 'RBLX2VRM Avatar' to Target Scene Now",
        on_apply_button
    )
    obs.obs_properties_add_button(props, "btn_open_dock", "Open Expression & Keybind Deck (/dock)", on_open_dock)
    obs.obs_properties_add_button(props, "btn_pause_hk", "Pause Global Hotkeys 30s (For OBS Settings -> Hotkeys)", on_pause_global_hk)
    obs.obs_properties_add_button(props, "btn_test_joy", "Test Expression: Joy (^w^)", on_test_joy)
    obs.obs_properties_add_button(props, "btn_test_neutral", "Reset Expression: Neutral (:3)", on_test_neutral)
    return props
end

function script_load(settings)
    script_update(settings)
    obs.obs_frontend_add_event_callback(on_frontend_event)

    for _, def in ipairs(HOTKEY_DEFS) do
        local query_path = def.query
        local hk_id = obs.obs_hotkey_register_frontend(
            def.id,
            def.label,
            function(pressed)
                if pressed then
                    http_get_silent(query_path)
                end
            end
        )
        hotkey_ids[def.id] = hk_id
        local saved_array = obs.obs_data_get_array(settings, def.id)
        if obs.obs_data_array_count(saved_array) > 0 then
            obs.obs_hotkey_load(hk_id, saved_array)
        elseif def.def_key ~= nil and not obs.obs_data_get_bool(settings, "hotkeys_initialized") then
            local def_arr = obs.obs_data_array_create()
            local def_item = obs.obs_data_create()
            obs.obs_data_set_string(def_item, "key", def.def_key)
            obs.obs_data_set_bool(def_item, "alt", true)
            obs.obs_data_set_bool(def_item, "control", false)
            obs.obs_data_set_bool(def_item, "shift", false)
            obs.obs_data_set_bool(def_item, "command", false)
            obs.obs_data_array_push_back(def_arr, def_item)
            obs.obs_hotkey_load(hk_id, def_arr)
            obs.obs_data_release(def_item)
            obs.obs_data_array_release(def_arr)
        end
        obs.obs_data_array_release(saved_array)
    end
    obs.obs_data_set_bool(settings, "hotkeys_initialized", true)

    if auto_apply_on_load then
        apply_to_target_scene(false)
    end

    watchdog_and_mic_tick()
    obs.timer_add(watchdog_and_mic_tick, 2000)
end

function script_unload()
    obs.timer_remove(watchdog_and_mic_tick)
end

function script_save(settings)
    obs.obs_data_set_bool(settings, "hotkeys_initialized", true)
    for _, def in ipairs(HOTKEY_DEFS) do
        local hk_id = hotkey_ids[def.id]
        if hk_id ~= nil then
            local saved_array = obs.obs_hotkey_save(hk_id)
            obs.obs_data_set_array(settings, def.id, saved_array)
            obs.obs_data_array_release(saved_array)
        end
    end
end
