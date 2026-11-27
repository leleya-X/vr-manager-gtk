# VR Manager GTK

一个 **libadwaita（GTK4 + Adwaita）** 小工具，把「在 Linux 上折腾 VR」的两件麻烦事收进两个页面：

- **机器配置**：枚举本机 GPU、管理 VR profile（Monado / WiVRn 启动参数）、启停 runtime。
- **Win 程序**：枚举所有 Proton/wine 容器（`compatdata`），检查并写入 OpenVR/OpenXR 配置，测试连通性。

![机器配置页](screenshots/machine.png)

![Win 程序页](screenshots/proton.png)

## 安装

AUR 风格的本地包，`yay` 可直接构建安装：

```bash
cd vr-manager-gtk
yay -Bi .        # 或：makepkg -si
```

包名 `vr-manager-gtk`，装到 `/usr/bin/vr-manager-gtk`，附带桌面入口与图标。
依赖 `python`、`python-gobject`、`gtk4`、`libadwaita`；可选 `protontricks`、`monado`、`wivrn`、`nvidia-prime`。

仓库里同时保留开发用的 `./vr-manager-gtk` 启动器（直接跑当前目录的脚本）。

## 依赖

| 依赖 | 用途 | 缺失时 |
|---|---|---|
| `python3` + PyGObject（GTK4） | 本体 | 必须 |
| `protontricks` | 深度测试（真进容器跑 `wine reg query`） | 深度测试按钮不可用，其余功能正常 |
| `monado-service` | Monado runtime | monado profile 无法启动 |
| `wivrn-server` | WiVRn runtime | wivrn profile 无法启动 |
| `prime-run` | 独显启动（`/usr/local/bin/prime-run` 包装脚本或系统版） | 「使用 prime-run」开关直接不显示，profile 按默认 GPU 启动 |
| `/usr/share/hwdata/pci.ids` | GPU 名字 | 显示为 `vendor [pci]` |

全部是**可选**的：缺哪个只是对应功能变灰，程序照常运行。

## 用法

```bash
vr-manager-gtk                    # 打开窗口（开发时用 ./vr-manager-gtk）
vr-manager-gtk --page proton          # 直接进「Win 程序」页
vr-manager-gtk --select <appid>       # 预选某个容器（compatdata 目录名）
vr-manager-gtk --start-profile "Monado 虚拟头显"   # 启动时自动拉起该 profile
vr-manager-gtk --selftest             # 不开 GUI，打印 GPU / runtime / 容器 / 检查结果
```

### 主菜单

标题栏右侧的 ☰：

- **首选项**（`Ctrl+,`）：新建 profile 是否默认 prime-run、切换 OpenXR runtime、重置 profile、清空运行日志
- **关于 VR Manager**（`F1`）：版本与项目信息

![首选项](screenshots/preferences.png)

### 机器配置页

- **GPU**：PCI 地址、驱动、`cardX`/`renderDX`、vendor/device、**runtime 电源状态**（每 3 秒刷新）。
- **VR Profiles**：每行直接带「启动 / 停止 / 更多」按钮，**状态每 3 秒就地刷新，不重建列表，所以选中与滚动位置不会跳**。一个 profile 包含：
  - 名称、runtime（`monado` / `wivrn` / `custom`）
  - 启动命令（默认 `monado-service` / `wivrn-server`）
  - 是否套 `prime-run`
  - 环境变量（每行 `KEY=VALUE`）
  - 附加参数
- 默认预置两个 profile：
  - `Monado 虚拟头显`：`DISPLAY=:0 SDL_VIDEODRIVER=x11 XRT_COMPOSITOR_FORCE_XCB=1 QWERTY_ENABLE=1 XRT_DEBUG_GUI=1`（qwerty 驱动，键鼠可控 HMD 与双手柄；焦点要在 `Monado! ✨⚡🔥` 那个 debug GUI 窗口上）
  - `WiVRn 无线串流`：直接 `wivrn-server`
- **Runtime 状态**：安装/运行情况、IPC socket、当前 `active_runtime.json`、xrizer、protontricks，并带 `monado`/`wivrn` 一键切换（调用 `~/.local/bin/xr-runtime`）。
- 启动 WiVRn 时若 `monado-service` 在跑会弹 `Adw.AlertDialog` 确认——两者抢同一个 `monado_comp_ipc`。
- 状态用三态图标区分：✓ 运行中 / ‖ 已安装未运行 / ✗ 异常，不会把「没启动」误报成故障。

profile 保存在 `~/.config/vr-manager/profiles.json`；
每次启动的 stdout/stderr 写到 `~/.cache/vr-manager/<profile>.log`，启动后 3 秒会检查是否立刻退出并提示。

### Win 程序页

左侧是 `Adw.OverlaySplitView` 的侧边栏，列出 `~/.local/share/Steam/steamapps/compatdata/*` 里所有带 `pfx` 的容器（名称取自 `appmanifest_<appid>.acf`，Proton 版本取自 `config_info`）。点刷新重新扫描时会**保留当前选中的容器**。

选中后右侧给出 11 项检查：

| 检查 | 含义 |
|---|---|
| `openvrpaths.vrpath` 指向 `C:\vrclient` | 否则 `openvr_api.dll` 报 `PathRegistryNotFound` |
| `C:\vrclient\bin\vrclient_x64.dll` | Proton 的 VR 桥是否已部署 |
| `wineopenxr.dll` | vrclient 依赖它，缺了会 `InterfaceNotFound` |
| 注册表 `state=1` | 告诉 Proton「VR 已就绪」 |
| `PROTON_VR_RUNTIME` 可用 | **必须写 runtime 根目录**；写成 `.../bin/linux64` 会双重拼接 |
| `openvr_vulkan_instance_extensions` | xrizer 需要的 Vulkan 扩展声明 |
| 未设置 `openxr_vulkan_*` 毒键 | 这两个会让 DXVK 在 `vkCreateDevice` 中段错误 |
| 当前 OpenXR runtime 可用 | `active_runtime.json` 的库是否存在 |
| IPC socket | runtime 是否在跑 |
| xrizer 已安装 | `/opt/xrizer/bin/linux64/vrclient.so` |
| 运行中的 runtime | monado / wivrn 进程 |

按钮：

- **应用标准 VR 配置**：直接改文件——prefix 里的 `openvrpaths.vrpath`，以及 `user.reg` 中 `Software\Wine\VR` 段（`state` / `PROTON_VR_RUNTIME` / `openvr_vulkan_instance_extensions`），顺带清掉 `openxr_vulkan_*` 毒键。**不启动 wine，毫秒级完成**（早先逐个 `protontricks -c 'wine reg add'` 要几分钟，看起来像卡死）。
- **移除 VR 配置**：删掉 `openvrpaths.vrpath`、以及 `user.reg` 里的 `Software\Wine\VR` 段（同样不启动 wine）。
- **深度测试**：进容器跑 `wine reg query "HKCU\Software\Wine\VR"`，验证注册表真的可读（30~120 秒，异步不卡界面）。

耗时按钮统一三态：`写入/开始` → `写入中…/检查中…` → `完毕` →（3 秒）恢复，前两态不可点击。
- **打开目录**：`xdg-open` 该 prefix。

## 界面

基于 libadwaita：`Adw.ApplicationWindow` + `Adw.ToolbarView` + `Adw.ViewSwitcher` 做顶部切换，
`Adw.PreferencesPage` / `Adw.PreferencesGroup` / `Adw.ActionRow` 组织内容，
`Adw.ToastOverlay` 做提示，`Adw.AlertDialog` 做确认，`Adw.StatusPage` 做空状态。
跟随系统亮/暗色主题，不需要自己写 CSS（只留了几个状态色的小类）。

## 设计上的两个坚持

1. **绝不唤醒独显**：GPU 枚举只读 `/sys/class/drm`、`/sys/bus/pci/devices/*/power/runtime_status` 和 `pci.ids` 文本。
   实测 `lspci` 会读 PCI config space 从而把独显从 `suspended` 拉起，所以这里不用它（程序里有注释说明）。
2. **子进程 stdin 用管道**：`monado-service` 的 stdin 必须是可 poll 的 fd，否则 `epoll_ctl(stdin) failed` 直接退出；
   `Popen(stdin=PIPE)` 顺便解决了这个坑。

## 已知限制

- GUI 自身用 GTK4（`GSK_RENDERER=gl`），跑在核显上，不碰独显；但**启动 prime-run profile 会让独显醒着**，属预期。
- 「应用标准 VR 配置」依赖 `protontricks`，首次调用会起一次 pressure-vessel，慢是正常的。
- 只识别 Steam 的 `compatdata`；Lutris/Heroic 前缀需要手工加（欢迎提需求）。
