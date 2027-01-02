# 在四种 ARM 仿真平台上运行签名 MT 程序

[English](prototype.md) · [传送签名程序包](transfer.zh-CN.md) · [部署设计](README.zh-CN.md) · [逐镜像结果](qemu-results.json) · [MCU 工具链](../../edge/mcu/README.md)

工作站编译并验证动作程序。Linux 监控程序安装签名镜像，操作员可以通过本地控制台或固定主机密钥的 OpenSSH 连接启动。增益图、状态、联锁和驱动调用都在 ARM 上执行。桥接模式为每次运行新建 MuJoCo 仿真环境。离线模式把已验证的桥接调用和响应编入镜像，在每次调用时核对请求。

**仅限仿真。** 原型拒绝硬件配置。MCU 通过 QEMU 半主机接口访问主机，只能运行可信固件。Linux 监控程序充当 MCU 网关。实板、安全启动、设备端独立看门狗、硬件停机延迟和实时期限仍待验证。

## 复现验证

在 x86-64 Linux 上准备 Python 3.12 项目测试环境以及 `edge` 和 `mujoco` 可选依赖、Go 1.22 或更高版本、OpenSSL、OpenSSH 客户端和服务端、GNU binutils、`qemu-user`、`gcc-arm-linux-gnueabihf`、`gcc-aarch64-linux-gnu` 及相应的静态交叉编译 libc 开发包。[MCU 安装脚本](../../edge/mcu/setup.sh)将其余工具放在 `.tmp/mcu`。使用普通用户运行 SSH 回环测试。测试只监听 127.0.0.1，生成临时主机密钥和操作员密钥，禁用转发并指定强制命令，系统 SSH 配置保持不变。

```sh
bash edge/mcu/setup.sh
work=$(mktemp -d "$PWD/.tmp/edge.XXXXXX")
openssl genpkey -algorithm Ed25519 -out "$work/private.pem"
openssl pkey -in "$work/private.pem" -pubout -out "$work/public.pem"
(
  cd edge/supervisor
  go test -race ./... && go vet ./...
  CGO_ENABLED=0 go build -o "$work/mt-edge" .
  CGO_ENABLED=0 GOARCH=arm GOARM=7 go build -o "$work/mt-edge-arm" .
  CGO_ENABLED=0 GOARCH=arm64 go build -o "$work/mt-edge-arm64" .
)
python -m demos.industrial_mt.verify_industrial_suite --jobs 6 --output "$work/gates"
python -m pytest -q edge/mcu/test_mcu.py
python -m tools.verify_edge_simulations --jobs 6 --out "$work/matrix" \
  --key "$work/private.pem" --public-key "$work/public.pem"
python -m tools.verify_edge_counterfactuals --jobs 2 --matrix "$work/matrix" \
  --out "$work/controls" --key "$work/private.pem" --public-key "$work/public.pem"
python -m tools.verify_edge_management --arm-supervisors --matrix "$work/matrix" \
  --out "$work/managed" --supervisor "$work/mt-edge" --public-key "$work/public.pem"
python -m tools.verify_edge_faults --matrix "$work/matrix" --out "$work/faults" \
  --supervisor "$work/mt-edge" --public-key "$work/public.pem"
```

结果写入 `gates/verified.json`、`matrix/report.json`、`controls/report.json`、`managed/managed.json` 和 `faults/faults.json`。每个镜像旁边的证据目录保存输入清单、优化后的位码、目标文件、证明名称、C 布局检查、链接映射、段信息、编译命令和库文件摘要。签名私钥留在工作站，目标端只接收用于验证的公钥。

## 安装与运行

[操作示例](prototype.md#use-one-package)使用上面的工作目录，给出多目标构建、本地桥接、离线和 SSH 操作的完整命令。每次构建使用新的输出目录。默认端口名选择桥接模式，JSON 配置只含 `target`、`io` 和 `limits`。[构建器](../../pymybot/edge/build.py)支持多个 `--profile`。可用 `--bindings` 传入非敏感的编译期绑定，用 `--fixture` 传入按顺序排列的设备、参数和响应三元组。

原生 Linux ARM 使用相应的监控程序，省略 `--runner`。配置时独立选择受信公钥和策略，建立全新的私有目录。仿真使用受信任的绝对路径命令前缀，监控程序在其后添加已验证镜像的只读文件描述符。每个 SSH 公钥应绑定独立的操作员身份和权限。[回环测试](../../tools/verify_edge_management.py)演示了强制命令和连接配置。

客户端发送启动请求前先保存票据。连接中断后用票据查询状态，禁止重试结果不明的写操作。监控程序保留最近一次运行的结果，在首次调用前持久化已消耗的序号。替换镜像通过无设备访问的自检后才切换活动槽。查询已被淘汰的记录会返回未知状态。本地运行有绝对时限。远程运行还要求所有者每隔租期的三分之一续租一次。停止锁存后禁止新的桥接请求，已获准的调用仍可能产生效果。

## 验证结果

[逐镜像报告](qemu-results.json)对应提交 `7674364` 中的源文件。运行启动时的提交为 `ffee822`，报告同时记录了实际验证脚本的摘要。环境为 Python 3.12.3、llvmlite 0.50.0、LLVM 22.1.0、Z3 5.5.0、MuJoCo 4.2.0、Go 1.27.5 和 QEMU 8.2.2。Linux 使用 GCC 13.3.0，固件使用 Arm GNU 13.2.Rel1 和 newlib，AN521 使用 Zephyr 3.7.0。

| 仿真平台 | 直接运行通过数 | 最大绝对误差 | 升降台恢复 ELF 字节数 | 云台恢复 ELF 字节数 |
| --- | ---: | ---: | ---: | ---: |
| Linux ARMv7-A 硬浮点 | 22/22 | 5.55e-17 | 678,644 | 634,184 |
| Linux ARMv8-A AArch64 | 22/22 | 2.22e-16 | 908,736 | 909,080 |
| 裸机 ARMv7E-M AN386 | 12/12 | 2.13e-14 | 245,300 | 212,668 |
| Zephyr ARMv8-M AN521 | 12/12 | 2.13e-14 | 576,720 | 544,812 |

ELF 大小含桥接镜像中的元数据。68 次构建累计得到 4,560 项编译器证明结果和 272 项部署证明结果，全部为 `unsat`。四个[部署性质](../../formal/edge_deployment.py)覆盖准入、独占所有权、序号消耗和停止锁存。每项都检查前提可满足、反例不可满足、错误变体能产生反例。模型假定密码库和操作系统原语正确，证明范围不包含完整的 Go 或固件二进制文件。

- 工作站五道验证关全部通过。40 个工业案例含 18 个故障场景，2,614 项编译检查通过，解释器与 LLVM 结果完全一致，167,760 个物理积分步无告警。完整测试通过 3,395 项，跳过 173 项，源文件指纹保持不变。
- 升降台和云台的六个程序通过了 24 次桥接、24 次离线验证。两种 Linux 目标各运行 13 个工业增益图案例，共 26 次，其中包含上述 12 次桥接。另有四次复数配准与四元数腕部控制，以及两次回显验证。直接运行共记录 25,154 次调用、45,662 条回执、12 条回显和 146,190 个物理积分步，无告警。
- 48 个主要镜像分别在本地和 SSH 回环上启动，两种 Linux 监控程序也在 ARM QEMU 中运行。先核对每帧的 64 字节票据，再将票据清零比较。96 份记录均与直接运行逐字节一致。96 次重复启动均返回已保存的结果，没有再次生成记录。12 个刻意断开增益图反馈的变体均被工位断言识别。
- 每个平台的六项[故障和续租测试](../../tools/verify_edge_faults.py)覆盖首次写入确认后监控程序退出、停止、旧响应、调用阻塞、网关存活但租约过期，以及多次续租后成功完成运行。单元测试另覆盖中断上传、自检失败、篡改、错误策略和分配器耗尽。

**默认工作站的精度例外。** ARMv7 的 `finishing/delayed_hold` 在第 91 个周期出现一个 ULP 的 `sin(yaw)` 差异，导致扭矩相差两个 ULP。闭环反馈将最大回执误差放大到 `7.234052205262742e-6`，超出 `1e-10` 限制。ARMv7-A 测试在解释器和仿真环境启动前设置 `GLIBC_TUNABLES=glibc.cpu.hwcaps=-FMA`。使用同一签名镜像，2,500 条回执随即全部一致。[诊断程序](../../tools/verify_edge_counterfactuals.py)保留了两组结果。容差保持不变。约定的 JSON 向量参数按数值数组比较，其余文本精确比较。离线镜像保留目标端已验证的参数字节。

## 部署限制

[仿真协议](../../pymybot/edge/bridge.py)使用二进制帧、小端 binary64 和带长度的 UTF-8 文本。启动获准后，当前连接切换为桥接数据流，其他管理操作使用独立连接。单条记录上限 8 MiB，总上限 64 MiB。监控程序和工作站检查顺序、数量、终止状态及 SHA-256。固件只发送记录数量和状态，尚未实现设计中的分片重组和固件端摘要。

Linux 负责验签并运行单个仿真进程。MCU 的准入、槽位选择和租约检查由网关负责，MCU 执行 MT 和离线数据或桥接逻辑。实板仍需实现引导槽回退、串口交付、板端验签与租约检查、独立看门狗和输出禁止。Zephyr 仿真 ELF 含可写可执行段。静态限制和增益图临时空间估算无法给出内存峰值。部署第 5 关仍待实板验证，包括 10 ms 和 20 ms 周期下的实际时序。
