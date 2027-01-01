# 从 Windows、Linux 或 macOS 传送签名 MT 程序包

[English](transfer.md) · [四平台仿真与验证](prototype.zh-CN.md)

三种系统都可用作部署客户端。准备好与构建端版本一致的 `pymybot`、Python 和 OpenSSH 客户端。下面以离线仿真包 `lift/recovery` 为例，客户端无需交叉编译器或 MuJoCo。现有验证在 Linux 上通过 SSH 回环完成，Windows 和 macOS 的命令尚未在对应系统上实测。

## 选对接收端

| 构建配置 | 程序包目录名 | SSH 接收端 |
| --- | --- | --- |
| `linux-armv7hf` | `linux-armv7hf` | ARMv7-A 硬浮点 Linux 监控程序 |
| `linux-aarch64` | `linux-aarch64` | AArch64 Linux 监控程序 |
| `bare-v7em` | `mps2-an386` | 运行 QEMU AN386 的 Linux 网关 |
| `rtos-v8m` | `mps2-an521` | 运行 QEMU AN521 和 Zephyr 的 Linux 网关 |

原生 ARM Linux 使用匹配的 `mt-edge`，配置时省略 `--runner`。MCU 仿真由 Linux 网关验签，再用预先配置的 QEMU 命令启动固件。半主机接口可访问网关资源，只能运行可信镜像。当前流程仅限仿真，不会烧写实板。

1. 管理员通过独立可信渠道取得发布公钥、板卡配置和工位 SQL，用 `edge provision` 固定设备名、I/O 模式、资源上限和 HAL 策略。不要从待安装的包推导信任策略。按[配置示例](prototype.md#use-one-package)为每个操作员绑定 SSH 强制命令和相应权限。
2. 客户端通过独立渠道核对 SSH 主机密钥，存入 `lab.hosts`。`--identity` 指向本地操作员 SSH 私钥。仅允许本人访问该文件，在 Linux 或 macOS 上可执行 `chmod 600 ./operator`。**发布签名私钥始终留在签名端，绝不随包传送。**
3. 将整个程序包目录按原始字节复制到客户端。目录中只能有 `manifest.json`、`manifest.sig` 和 `image` 三个普通文件。不得改换行、重新保存 JSON 或只复制可执行文件。

## 通过固定主机密钥的 SSH 安装

将示例主机名、设备名和路径替换为管理员提供的值。先执行 `describe`，核对 `profile_sha256`、`hal_sha256` 和 `io`，本例应为 `fixture`。安装时 `--package` 接受目录，启动时接受已确认的清单 SHA-256。每次启动使用新的票据文件名。

### Windows PowerShell

```powershell
$remote = @('--device', 'table-1', '--ssh', 'operator@lab.example',
            '--known-hosts', '.\lab.hosts', '--identity', '.\operator')
$pkg = '.\matrix\linux-aarch64\lift\recovery\fixture\linux-aarch64'
python -m pymybot edge describe @remote
```

确认目标和策略后执行安装和启动。

```powershell
$id = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $pkg 'manifest.json')).Hash.ToLowerInvariant()
$result = python -m pymybot edge install @remote --package $pkg | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$result.ok -or $result.package -ne $id) { throw '未确认安装' }
python -m pymybot edge start @remote --package $id --ticket .\lift-01.ticket.json
```

### Linux 和 macOS（Bash 或 Zsh）

```sh
remote=(--device table-1 --ssh operator@lab.example --known-hosts ./lab.hosts --identity ./operator)
pkg=./matrix/linux-aarch64/lift/recovery/fixture/linux-aarch64
python -m pymybot edge describe "${remote[@]}"
```

确认目标和策略后执行安装和启动。客户端会在激活后重新查询并核对程序包 ID。

```sh
id=$(python -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$pkg/manifest.json") &&
python -m pymybot edge install "${remote[@]}" --package "$pkg" &&
python -m pymybot edge start "${remote[@]}" --package "$id" --ticket ./lift-01.ticket.json
```

## 查询或停止

远程启动期间保持连接，客户端会自动续租。连接中断后，用已保存的票据查询结果。切勿重新发送结果不明的启动请求。在另一终端重新定义上面的连接参数后，可用以下命令。需要停止时将 `status` 换成 `stop`。

```powershell
python -m pymybot edge status @remote --ticket .\lift-01.ticket.json
```

```sh
python -m pymybot edge status "${remote[@]}" --ticket ./lift-01.ticket.json
```

若要进行实时仿真，请改用已配置为 `bridge` 的接收端和对应签名包，在客户端安装 MuJoCo，并在仓库根目录为 `start` 追加 `--robot demos/industrial_mt/lift/robot.sql --module-path demos/industrial_mt/lift/modules`。工作站运行仿真环境，ARM 镜像执行增益图计算和控制循环。
