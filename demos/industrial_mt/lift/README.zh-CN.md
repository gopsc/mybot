# 四顶升缸同步举升台

[English](README.md) · [工业仿真套件](../README.zh-CN.md)

[MuJoCo 模型](modules/LiftTable.py)中，四个垂直顶升缸通过弹簧和阻尼器支撑 18 千克的台面，台面上偏心安装了 2 千克的工装。导向机构允许台面在重力作用下升降、横滚和俯仰。仿真步长为 1 毫秒。Python 驱动负责读写寄存器和采集物理量。[MT 程序](_cycle.mt)安排动作顺序，修正四个位置指令，并根据缸间高度差决定是否停机。

| 程序 | 工况 | 预期结果 |
| --- | --- | --- |
| [nominal.mt](nominal.mt) | 正常行程 | 带载举升 120 毫米。 |
| [recovery.mt](recovery.mt) | 对 A 缸施加 110 牛向下阻力，持续 200 毫秒 | 继续举升，阻力消失后将最大高度差恢复到 0.25 毫米以内。 |
| [jam.mt](jam.mt) | 机械限位将 A 缸行程限制在 60 毫米 | 终止上升，四个缸都以受阻缸的实测高度为目标，并报告标记 99。 |

## 增益图如何控制顶升缸

驱动把高度和按当前速度推算的 4 毫秒位移组成复数，两个分量的单位都是米。A 到 D 四路编码器的本地坐标系依次将这一复数乘以 1、i、−1 和 −i。增益图每 20 毫秒将读数转换到公共坐标系，执行四轮同步计算。每轮保留本地数值的一半，顺时针和反向输入的权重分别为 3/8 和 1/8。最后再将各节点的输出转回本地坐标系。

MT 程序消除编码器的安装角度，从每个节点的输出中减去本地读数，取差值的实部与虚部之和乘以 0.35，修正该缸的位置指令。基准上升速度为每秒 60 毫米。实测最大高度差首次达到或超过 2.3 毫米时立即停止上升。行程从带载静置 400 毫秒后的位置算起。

在恢复工况中，上升期间采样到的最大高度差为 1.926 毫米。保持增益图运行但将修正系数改成零后，高度差达到 2.526 毫米并触发联锁停机。[验证程序](assertions.py)独立重算四轮加权结果，并逐一核对各缸下一条指令。以上容差只适用于本仿真模型。

## 在仓库根目录运行

```sh
cell=demos/industrial_mt/lift
python -m pymybot run --no-agent --robot "$cell/robot.sql" --module-path "$cell/modules" \
  --input "$cell/recovery.mt" --backend llvm
python -m demos.industrial_mt.verify_industrial_suite --cell lift --jobs 2 --output .tmp/lift
python -m tools.bench_industrial_mt --cell lift --jobs 2 --repeat 5
```
