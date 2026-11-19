# Smart Power Strip

Home Assistant 自定义集成，用于接入一个云端智能插排。

> GitHub 仓库目标：`sxzcy/ha-smart-power-strip`。

## 支持能力

- 通过配置流添加设备，使用 MAC 地址作为唯一标识。
- 轮询云端状态，默认轮询间隔为 30 秒。
- 暴露温度、目标温度、功率、报警阈值和联动停用相关诊断传感器。
- 暴露插孔开关、灯控插孔和联动停用按钮。
- 支持诊断数据，默认不暴露完整原始协议帧。

## HACS 仓库结构

```text
custom_components/smart_power_strip/
  __init__.py
  manifest.json
  config_flow.py
  coordinator.py
  protocol.py
  brand/
  translations/
  ...
hacs.json
README.md
LICENSE
```

## 安装

1. 在 HACS 中添加自定义仓库，类别选择 `Integration`。
2. 安装 `Smart Power Strip`。
3. 重启 Home Assistant。
4. 在 Home Assistant 的集成页面添加 `Smart Power Strip`。

## 配置项

- `Device MAC`：智能插排 MAC 地址，支持带冒号或短横线格式。
- `Name`：设备显示名称。
- `Cloud host`：默认 `www.ifish7.com`。
- `Cloud port`：默认 `9955`（有效范围 1 到 65535）。
- `Polling interval`：轮询间隔，范围 5 到 3600 秒。云端连续连接失败时会自动指数退避（最高 300 秒），连接恢复后立即还原为已配置的轮询间隔。

## 安全提示

- 厂商云端协议基于明文 TCP Socket，并使用设备 MAC 地址加时间戳完成登录认证（无 TLS 加密、无独立口令）。
- 请妥善保管设备 MAC 地址，**避免在公开截图、日志或 Issue 中暴露完整 MAC**。本集成的诊断导出默认对 MAC 及原始协议帧做脱敏处理。

## 发布前清单

- 推送前确认 manifest 中的 documentation、issue tracker 和 code owner 与 GitHub 仓库一致。
- 根据实际开源策略更新 `LICENSE`。
- 使用真实设备在测试 HA 实例中验证配置流、重载、卸载和实体状态。
- 创建正式 GitHub 仓库前确认 `domain` 是否保持为 `smart_power_strip`；发布后再改 domain 会影响现有配置入口。
