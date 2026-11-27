# Smart Power Strip (v1.0.1)

Home Assistant 自定义集成，用于接入玄朵 / iFish SW10（`Six_4F` 协议族）智能鱼缸插排，实现 **100% 脱离云端、纯本地局域网独有、全协议功能覆盖**，同时保留云端 Socket 兼容模式。

> GitHub 仓库：`sxzcy/ha-smart-power-strip`

## v1.0.0 核心特性

- **彻底脱离云端（`local` 本地直连推送）**：
  - 在 Home Assistant 本机监听 TCP `0.0.0.0:9955`，仅放行配置白名单 MAC 设备；
  - 接收插排 10 秒主动推送全量帧（`0x08`）并即时刷新实体，自动响应上线本地时区授时帧（`0x01`）；
  - 支持原生 **UDP `333` `0x07` 服务改写服务**（`smart_power_strip.provision_local_server`），可直接把插排固件目标地址指向 Home Assistant 局域网 IP（无需依赖 DNS 劫持），配合路由器防火墙禁止插排出 WAN，实现物理级 100% 断云。
- **完整硬件协议覆盖**：
  - **加热棒通道开关与目标温度（`switch` + `number`）**：实机与官方 APK 验证通道 7 在 `Six_4F` 固件中为温控模式位（`0` = 加热模式 / 给加热棒供电，`1` = 制冷模式 / 水温低于目标时断开供电）；集成已按正确极性映射为 `switch.heater_power`（开 = 加热通电，关 = 断电），并配套 `number.heat_target_temperature_set`（`0x0E`，`15.0–34.0 °C` 安全限幅）；
  - **高低温报警（`0x05`）**：提供报警总开关（`switch`）、低温/高温阈值可调实体（`number`，支持 `low < high` 校验）及实时触发二元传感器（`binary_sensor`）；
  - **一键喂食停泵完整控制（`0x0C` + `0x15 sub=0x09`）**：支持一键开启与提前取消（`switch.feeding_mode`），并支持自定义停泵时长（`1–60` 分钟）与参与通道掩码（通道 1–6）；
  - **水温探头硬件校准（`0x16/0x15 sub=0x0B`）**：读取探头原始温度与偏差，支持按偏差数值实体或标准温度服务校准（`±5.0 °C` 保护）及一键归零；
  - **硬件内置定时体系（`0x16/0x15`）**：
    - `0xF1..F6`：通道 1–6「全天防误关自恢复模式」（手动关闭 10 分钟后硬件自动复电，断网/断 HA 仍由插排独立保障，适合循环水泵）；
    - `0x01..06`：每通道最多 10 组时段定时读/写/清空；
    - `0xE1..E6`：每通道精确到秒的循环定时（开/关时长 `HH:MM:SS`）读/写/关闭；
  - **电量兼容检测（`0x16 sub=0x08`）**：自动识别无真实计量芯片批次返回的占位序列，避免脏数据污染能源面板；`energy_today` / `energy_month` 默认禁用，按需启用。
- **零破坏升级兼容**：100% 保留 `v0.4.0` 全部已有实体 `unique_id` 与平台归属。
- **隐私脱敏诊断**：诊断导出默认屏蔽 MAC 地址与原始十六进制协议帧。

## 实体清单

| 平台 | 实体 Key | 说明 |
| --- | --- | --- |
| `switch` | `relay_1`, `relay_3`, `relay_4`, `relay_6`, `heater_power` | 插孔 1/3/4/6 与 7 号加热棒开关（`on` = 加热通电 `0`，`off` = 断电 `1`） |
| `switch` | `feeding_mode` | 喂食停泵模式（开 = 触发，关 = 提前取消 `0x0C 0x00`） |
| `switch` | `temperature_alarm` | 高低温报警总开关（配置类） |
| `switch` | `auto_recovery_ch1`..`auto_recovery_ch6` | 通道 1–6 10 分钟防误关自恢复开关（配置类） |
| `light` | `deng_1`, `di_wu_tong_dao` | 2 号 / 5 号灯控插孔（兼容旧版） |
| `button` | `feed_now` | 一键停泵触发按钮（兼容旧版） |
| `number` | `heat_target_temperature_set`, `warning_low_temperature_set`, `warning_high_temperature_set` | 加热目标温度（`15.0–34.0 °C`）与低/高温报警阈值设置（配置类） |
| `number` | `feed_duration_set`, `temperature_calibration` | 喂食停泵时长（1–60 分钟）与探头校准偏差（`±5.0 °C`） |
| `binary_sensor` | `heating_active`, `temperature_alarm_active`, `local_connected` | 加热运行中、报警触发、本地直连在线状态 |
| `sensor` | `water_temperature`, `heat_target_temperature`, `power`, `warning_low_temperature`, `warning_high_temperature`, `feed_duration`, `feed_select_mask`, `feed_status_mask`, `feed_summary_raw` | 原有核心与诊断传感器（兼容旧版） |
| `sensor` | `raw_water_temperature`, `hardware_timers`, `energy_today`（默认禁用）, `energy_month`（默认禁用） | 探头原始水温、硬件定时汇总（属性含 6 路完整定时与喂食通道）、今日/当月电量 |

## 服务清单

所有服务位于 `smart_power_strip` 域下（单设备环境可省略 `entry_id` / `mac`）：

- `smart_power_strip.set_feeding_config`：写入喂食停泵时长（`duration_minutes`）与参与通道列表（`select_channels` / `turn_on_channels`）。
- `smart_power_strip.calibrate_temperature`：按标准温度计读数校准（`standard_temperature`）或归零（`reset: true`）。
- `smart_power_strip.set_channel_schedule`：写入或清空通道 1–6 的时段定时槽位（`slot: 1..10`，`start_time` / `end_time` 格式 `HH:MM`，或 `clear: true`）。
- `smart_power_strip.set_channel_cycle`：写入或关闭通道 1–6 的循环定时（`open_duration` / `close_duration` 格式 `HH:MM:SS`，或 `disable: true`）。
- `smart_power_strip.set_auto_recovery`：切换通道 1–6 的 10 分钟防误关自恢复模式。
- `smart_power_strip.refresh_extended_state`：立即重新拉取全部 `0x16` 扩展状态（校准、喂食配置、电量、6 路定时）。
- `smart_power_strip.provision_local_server`：向局域网插排发送 UDP `333` `0x07` 帧，将固件目标服务器永久改写为 Home Assistant 局域网 IP（最大 20 ASCII 字符）。

## 彻底断云本地直连配置步骤

1. 在 Home Assistant 集成选项中设置 `connection_mode` 为 `local`，保持监听 `0.0.0.0:9955`。
2. **方式 A（推荐，原生免 DNS 劫持）**：调用服务 `smart_power_strip.provision_local_server`，例如：
   ```yaml
   service: smart_power_strip.provision_local_server
   data:
     device_ip: "192.0.2.10"
     server_host: "192.0.2.2"
   ```
   插排确认后立即重连至 Home Assistant `9955` 端口，并在掉电重启后保持该目标地址。
3. **方式 B（兜底，路由器本地 DNS）**：可在主路由器保留 `www.ifish7.com -> <Home Assistant IP>` 的本地 DNS A 记录，作为插排恢复出厂设置时的自动回落保障。
4. **物理断云（可选）**：在路由器防火墙为插排固定 IP 添加禁止访问外部 WAN（`Internal -> External BLOCK`）规则，同时保留局域网内与 Home Assistant 的通信。
5. 如需切回官方云端：取消防火墙规则，调用 `provision_local_server` 将 `server_host` 设回 `www.ifish7.com`，并在集成选项切回 `cloud`。

## 安全提示

- 厂商云端协议基于明文 TCP Socket，并使用设备 MAC 地址加时间戳完成登录认证（无 TLS 加密、无独立口令）。
- 强烈建议使用 **本地直连模式（`local`）+ 防火墙禁出 WAN**，将所有控制与状态流量完全限制在局域网内。
- 请妥善保管设备 MAC 地址，**避免在公开截图、日志或 Issue 中暴露完整 MAC**。本集成的诊断导出默认对 MAC 及原始协议帧做脱敏处理。
