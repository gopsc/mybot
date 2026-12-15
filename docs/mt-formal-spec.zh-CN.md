# 矩阵动作语言（`.mt`）形式化规范

[English](mt-formal-spec.md) · [原生运行时 ABI](mt-runtime-abi.zh-CN.md) · [形式化验证说明](../formal/README.zh-CN.md) · [动作脚本参考手册](../skills/pymybot-scripting/references/action-mt.md)

本文档定义 `.mt` 矩阵动作领域特定语言（DSL）的词法与语法文法、静态类型系统、文件展开规则、操作语义与资源上限。面向操作员的脚本写法与示例请参考 [动作脚本参考手册](../skills/pymybot-scripting/references/action-mt.md)。

---

## 1. 概述

一个 `.mt` 程序将有限个源码块展开为有序的动作与声明树。执行过程依赖两个运行时上下文：

- **变量注册表** $\sigma$（包含硬件器件、守护进程、结构 SQL 静态声明与会话覆盖层）；
- **协作式预算** $\beta$（停止信号、取消标志、超时截止时间，以及深度和步数计数器）。

一次运行的可观测输出 $O$ 包括：
1. 按顺序发生的驱动调用及其参数；
2. 实时回显的回执（`?` 单元格）；
3. 受限的输出回执列表；
4. 当前作用域中可见的变量写入；
5. 首个发生的错误（若有）。

> **非事务性副作用：** 驱动在返回错误前可能已经操作了真实硬件。失败会干净地回滚变量作用域，但不会声称撤销已发出的物理硬件动作。

---

## 2. 词法结构与源码位置

- **编码与上限：** 不含 NUL 字节的 UTF-8 文本，最大 **8 MiB**。
- **换行符：** `CRLF` 与 `LF` 语义完全等价。
- **源码位置：** 细粒度词法分析器（[`pymybot/compiler/lexer.py`](../pymybot/compiler/lexer.py)）记录原输入中的半开字节区间，行号与 Unicode 码点列号均从 1 开始。
- **空白与注释：** 空格、Tab、CR、LF 用作单元格分隔符（换行仅分隔单元格，**不**结束数据行）。引号外的 `#` 到行尾或文件尾为注释。
- **双引号片段：** 双引号（`"..."`）内保护分隔符（`;`、空白、`@`、`#`），使整段作为一个单元格；引号内 `\` 转义紧随其后的字符，禁止出现字面换行。词法阶段保留引号与转义符供后续表达式解析器处理。
- **块与行边界：**
  - 在文件开头，或块标记、`;`、注释之后，`@` 开启一个块头（`@块名`），块名延续到下一个引号外空白、注释或 EOF。
  - 单独的 `@` 闭合最内层已打开的块。
  - 每个非空数据行在遇到块边界前必须以引号外 `;` 结束；空行（连续 `;`）被忽略。
  - 源码中最多同时打开 **32** 层块。
  - 块外部仅允许空白和注释，任何多余词元都会被拒绝。

### 文法（EBNF）

下文使用 `{ ... }` 表示零次或多次重复，`[ ... ]` 表示可选部分，`|` 表示分支。单元格切分优先于 `action-cell`、`ref` 与 `expr` 的解析；块名或单元格内并排出现的终结符属于同一个词元，中间不含未加引号的空白。

```ebnf
program       = { top } ;
top           = executable | declaration | reflex | include | merge | replay ;
executable    = action | guard | loop | parallel ;
declaration   = alias | vars | struct ;

action        = "@Action" , { row | inner } , close ;
guard         = "@if(" , expr , ")" , { row | inner } , close ;
loop          = "@while(" , expr , ")" , { row | inner } , close ;
parallel      = ("@Parallel" | "@parallel") , branch , { branch } , close ;
branch        = executable | declaration ;
inner         = branch | merge ;
reflex        = "@Reflex(" , device-id , ")" , { row | inner } , close ;

alias         = "@Alias" , row , { row } , close ;
vars          = "@Vars" , row , { row } , close ;
struct        = "@Struct(" , id , ")" , header-tail , json-value , struct-end ;
include       = "@Include" , { row } , close ;
merge         = "@Merge" , { row } , close ;
replay        = "@Replay" , { row } , close ;
close         = "@" ;

header-tail   = { space | tab | cr } , [ comment ] , lf ;
struct-end    = line-prefix , "@" , { space | tab } , [ comment ] , (eol | eof) ;

row           = source-cell , { source-cell } , ";" ;
source-cell   = segment , { segment } ;
segment       = quoted | unquoted-nondelimiter ;
quoted        = '"' , { nonquote-nonbackslash-nonlf | "\" , nonlf } , '"' ;

action-header = name-part , "." , name-part ;
name-part     = literal-name | wrapped ;
action-cell   = "-" | "?" | wrapped | capture | matrix-number ;
wrapped       = "$(" , expr , ")" ;
capture       = "$" , ref , "=" , receipt-key , { "." , receipt-key } ;
ref           = id , { selector } ;
selector      = "." , id | "[" , expr , "]" ;

expr          = disjunction ;
disjunction   = conjunction , { "||" , conjunction } ;
conjunction   = comparison , { "&&" , comparison } ;
comparison    = sum , { ("==" | "!=" | "<" | "<=" | ">" | ">=") , sum } ;
sum           = product , { ("+" | "-") , product } ;
product       = unary , { ("*" | "/" | "%") , unary } ;
unary         = { "+" | "-" | "!" } , primary , { selector } ;
primary       = decimal | string | id | "(" , expr , ")" ;

id            = letter-or-underscore , { letter-or-underscore | digit } ;
device-id     = letter-or-underscore , { letter-or-underscore | digit | "-" } ;
matrix-number = [ "+" | "-" ] , ( decimal | hexadecimal ) ;
decimal       = (digits , [ "." , { digit } ] | "." , digits) ,
                [ ("e" | "E") , [ "+" | "-" ] , digits ] ;
hexadecimal   = ("0x" | "0X") , (hex-digits , [ "." , { hex-digit } ] | "." , hex-digits) ,
                [ ("p" | "P") , [ "+" | "-" ] , digits ] ;
string        = '"' , { plain-string-char | '\\' | '\"' | '\n' | '\t' | '\r' } , '"' ;
digits        = digit , { digit } ;
hex-digits    = hex-digit , { hex-digit } ;
letter-or-underscore = "A"…"Z" | "a"…"z" | "_" ;
digit         = "0"…"9" ;
hex-digit     = digit | "A"…"F" | "a"…"f" ;
eol           = lf | cr , lf ;
comment       = "#" , { nonlf } ;

json-value    = json-ws , json-item , json-ws ;
json-item     = json-object | json-array | json-string | json-number | "true" | "false" | "null" ;
json-object   = "{" , json-ws , [ json-pair , { json-ws , "," , json-ws , json-pair } ] , json-ws , "}" ;
json-pair     = json-string , json-ws , ":" , json-value ;
json-array    = "[" , json-ws , [ json-value , { "," , json-value } ] , json-ws , "]" ;
json-string   = '"' , { json-plain | "\" , json-escape } , '"' ;
json-escape   = '"' | "\" | "/" | "b" | "f" | "n" | "r" | "t"
              | "u" , hex-digit , hex-digit , hex-digit , hex-digit ;
json-number   = [ "-" ] , ( "0" | "1"…"9" , { digit } ) , [ "." , digits ] ,
                [ ("e" | "E") , [ "+" | "-" ] , digits ] ;
json-ws       = { space | tab | cr | lf } ;
```

### 结构约束

- **矩阵表与隐式动作块：** 可执行块体内连续出现的数据行组成一张矩形表（表头 + 零或多行数据）。纯 `@Action` 直接保留这些行；与子块混排，或写在 `@if`、`@while`、`@Reflex` 内的矩阵行会在原位置归约为隐式 `@Action` 子块。
- **`@Parallel` 子块：** 每个分支必须是显式子块，`@Parallel` 内任何位置出现裸矩阵行都属于语法错误。
- **顶层限定：** `@Reflex(name)` 与 `@Include` 只能出现在顶层；局部 `@Merge` 必须紧邻在其目标纯矩阵之前（或多个连续 `@Merge` 之前）。`@Replay` 可出现在顶层或任意可执行 body 内，但不能直接作为 `@Parallel` 的子块（需包在 `@Action` 中）。
- **声明表模式：**
  - `@Alias`：需包含 `name`、`alias` 列；字面单元格原样存储（含引号）。
  - `@Vars`：需包含 `name`、`value` 列，可选任意顺序的 `round`、`precision`（0..15）；`value` 接受 `matrix-number` 或 `$(expr)`；`value`/`round`/`precision` 支持 `-` 纵向继承，`name` 不继承。
  - `@Struct(name)`：从声明行的下一行起按原始 JSON 解析，直到独占行首的 `@` 结束。对象键不可重复，所有数字必须是有限的 IEEE-754 binary64，字符串须合法 UTF-8（代理对解码为标量码点），嵌套深度 ≤ 32，ASCII 紧凑序列化 ≤ 8 MiB，保留对象键序。
  - `@Include` 与 `@Replay` 仅支持 `path` 列；`@Merge` 支持 `path` 与可选整数 `phase`；空指令无操作。
  - `@Replay` 目标在任意嵌套层级都允许可执行块（`@Action`、`@if`、`@while`、`@Parallel`）与声明（`@Alias`、`@Vars`、`@Struct`）；`@Reflex` 定义和文件指令（`@Include`、`@Merge`、`@Replay`）会被拒绝；空目标同样报错。被重放文件的顶层声明属于该文件自己的词法作用域（隐式 `@Action` 作用域）：执行期间遮蔽外层同名变量，退出时恢复，不改变调用方作用域。
- **动作表头：** `literal-name` 为非空单元格文本，整个表头在平衡括号与引号外恰有一个分隔点 `.`；`receipt-key` 为点分隔的非空键名片段。

---

## 3. 类型系统与表达式语义

令 $\Gamma$ 将变量名映射到绑定类别与可能的 JSON 值标签。六种动态值标签如下：

| 标签 | 含义 | 示例 |
| --- | --- | --- |
| `N` | 有限 IEEE-754 binary64 浮点数 | `42`、`-2.5`、`1e3` |
| `T` | UTF-8 文本字符串 | `"servo0"`、`"a b"` |
| `B` | 布尔值 | `a < b` 的结果、`state.enabled` |
| `O` | JSON 对象（`@Struct` 根或成员） | `{"x": 1}` |
| `A` | JSON 数组（`@Struct` 根或成员） | `[10, 20]` |
| `Z` | JSON `null` | `null` |

### 接收端（Sink）类型要求

| 使用位置 | 允许的标签 | 说明 |
| --- | --- | --- |
| `@if(...)` / `@while(...)` 条件 | `B` | 禁止隐式真值转换（`@if(1)` 报错） |
| 动态 `<device>` / `<param>` 表头 `$(...)` | `N`、`T` | 渲染为文本（拒绝 `O`/`A`/`B`/`Z`） |
| 驱动动作参数 `$(...)` | `N`、`T`、`O`、`A` | `O`/`A` 序列化为紧凑 JSON；拒绝 `B`/`Z` |
| `@Reflex` 实参 `$(...)` | `N`、`T` | 仅限标量（拒绝 `O`/`A`/`B`/`Z`） |
| `@Vars` 初值表达式 `$(...)` | `N` | 解析器仅可见 `@Vars` 与 `@Struct`（不可见 `@Alias`） |

### 类型判定与运算规则

- **字面量：** $\Gamma \vdash \text{decimal} : \text{N}$，$\Gamma \vdash \text{string} : \text{T}$。表达式 `$(...)` 内**没有** `true`/`false` 关键字（会按普通标识符解析）。十六进制浮点字面量仅支持在裸矩阵格或 `@Vars` 字面值中使用，不支持在 `$(...)` 内使用。
- **标识符：** 变量具有其当前绑定的标签；驱动与守护进程不可在表达式中直接读取。
- **运算符**（左结合，操作数从左到右求值）：

| 运算符 | 操作数签名 | 结果 | 运行时规则 |
| --- | --- | :---: | --- |
| `+` `-` `*` `/` `%` | `(N, N)` | `N` | `/` 与 `%` 拒绝 `+0.0` 和 `-0.0`；`%` 为 C 语义截断取余 `fmod`；结果必须有限 |
| `+`（文本拼接） | `(T, T)`、`(N, T)`、`(T, N)` | `T` | 数字按 `.15g` 渲染；禁止布尔值参与 |
| `<` `<=` `>` `>=` | `(N, N)` | `B` | 仅限数值大小比较 |
| `==` `!=` | `(X, X)`，$X \in \{\text{N}, \text{T}, \text{B}\}$ | `B` | 跨类型比较报错 |
| `&&` `\|\|` | `(B, B)` | `B` | 先校验左操作数标签为 `B`，再短路求值 |
| 一元 `+` `-` | `(N)` | `N` | 严格模式由内向外逐个校验（见下方方言说明） |
| 一元 `!` | `(B)` | `B` | 逻辑取反 |
| `v.k` | `v : O` | `v[k]` 的标签 | 仅读取 JSON 对象键 `k`，缺键报错 |
| `v[i]` | `v : A`, `i : N` | `v[i]` 的标签 | 下标须为有限、非负、整数且未越界 |

> **严格模式与兼容一元方言：** 静态检查（`pymybot check`）与 AOT 编译（`pymybot compile`）执行严格一元类型规则（`+`/`-` 要求 `N`，`!` 要求 `B`，且一元运算符计入 512 限额）。在线执行（`Robot.run`）为兼容历史脚本保留一元奇偶折叠规则（例如 `--"abc"`、`+"abc"`、`!!1` 仍可执行）。如需在静态检查中匹配运行期兼容方言，可传 `compat=True`。

### 舍入（`round`）与显示精度（`precision`）

- **`round=d`（`0..15`）：** 每次读取数值时，对最短十进制表示执行 `ROUND_HALF_UP` 四舍五入，改变**数值本身**（表达式计算、比较、Reflex 实参与驱动参数均可见）。
- **`precision=d`（`0..15`）：** 仅改变**文本渲染格式**，作用于直接引用 `@Vars` 作为驱动参数或 `Number.play()` 输出时；传给 `@Reflex` 的数字实参保持未格式化浮点数。

### 静态分析与未知运行期值

对于编译期无法确定具体标签的值（如驱动回执或可变 `@Struct` 成员），[`pymybot/compiler/sema.py`](../pymybot/compiler/sema.py) 传播可能标签集合，并在与接收端要求交集为空时报错。静态检查会遍历未调用的 `@Reflex` 与条件为假的分支；具体标签检查仍在运行期逐操作强制执行。

---

## 4. 文件展开（`@Include`、`@Merge` 与 `@Replay`）

1. **`@Include`（顶层文本拼接）：**
   - 按行序把相对 `.mt` 文件的顶层块复制到当前位置。
   - 允许非递归重复复制，禁止循环引用。
   - `path` 中的 `$(...)` 仅在展开阶段求值一次，仅可见声明该指令文件的顶层 `@Alias` 字面量与会话绑定（`--var`），随后经过沙箱路径检查（拒绝绝对路径、`..`、反斜杠、冒号、软链与 junction）。
   - 共享限额：合计最多 **32** 个引用项、展开深度 **32**、累计读取 **8 MiB**。
2. **顶层 `@Merge`：**
   - 合并 `@Alias`/`@Vars` 时离主脚本更近的定义胜出；兄弟片段同名且无父级覆盖时报错。
   - 顺序收集 `@Struct(name)`（注册时禁止重名）。
   - 每个输入仅保留第一张 `@Action`（丢弃后续 `@Action` 并告警）。
   - 重复引用同一片段报错，但 `*.once.mt` 在整个顶层 Merge 树中只合并一次。
3. **局部 `@Merge`：** 紧置于可执行体中某张纯矩阵之前，仅将纯矩阵片段横向合并到该表。
4. **横向矩阵合并（整数相位 $p \in [-100\,000, +100\,000]$）：**
   - 左右矩阵按**源码表头设备拼写**必须互不相交（运行期仍会检查动态解析后的重复 `(device, param)`）。
   - 若左表 $m$ 行宽 $u$、右表 $n$ 行宽 $v$，输出共 $\max(m, n + p)$ 数据行、宽 $u + v$。
   - 输出第 $r \ge 1$ 行取左表第 $r$ 行与右表第 $r - p$ 行，缺行补原始 `-`。
   - 当 $p < 0$ 且 $n > 0$：若 $-p \ge n$ 则报错；否则在丢弃前 $-p$ 行前，先沿每列向前追溯最近的非 `-` 源以播种首保留行。
   - 分配前强制检查上限：**20,000 行**与 **200,000 数据格**。
5. **`@Replay`（带作用域内联）：**
   - 展开阶段一次性读取每个相对 `.mt` 路径并将其块序列原地拼入；改写后的块共享调用处词法作用域与捕获，不创建调用会话。
   - 目标递归校验，任意层级允许可执行块与声明；`@Reflex` 定义及 `@Include`/`@Merge`/`@Replay` 指令一律拒绝；空目标报错。
   - 目标顶层声明属于该文件自己的作用域：存在顶层声明时，整个目标块序列包入隐式 `@Action` body，使声明在进入时安装、在被重放文件内遮蔽外层同名变量、退出时恢复。声明只影响该文件的词法作用域；写入未被该文件声明的名字仍遵守普通词法捕获规则。无顶层声明的目标直接拼接其块。
   - `@Replay` 可位于顶层或任意可执行 body（`@Action`、`@if`、`@while`、`@Reflex` body 及 `@Parallel` 分支 body），但不可直接作为 `@Parallel` 子块。
   - 路径表达式、沙箱检查、相对声明文件目录解析、共享包含限额与依赖追踪均与 `@Include` 一致；重复引用同一目标会重复复制（不采用 `once` 语义）。

---

## 5. 操作语义（状态转移系统）

记单步状态转移为 $\langle C, \sigma, \beta, O \rangle \to \langle C', \sigma', \beta', O' \rangle$：
- $C$：当前指令与续体栈（待派发行计划、挂起的 `@Parallel` PC、活动 `@Reflex` 回执汇点）。
- $\sigma$：不可变结构底座、可变覆盖层与词法保存帧。
- $\beta$：停止标志、取消事件、超时截止时间与深度/步数计数器。
- $O$：有序驱动调用轨迹、回执与回显记录。

| 阶段 | 转移规则 |
| --- | --- |
| **1. 运行入口** | 压入会话层保存当前覆盖。收集顶层 `@Reflex` 定义（禁重名）。提前注册顶层标量/`@Struct` 声明，再应用调用方 `--var` 绑定。顶层须至少包含一个可执行块。正常或异常退出时恢复会话层。 |
| **2. 顺序体与词法作用域** | 检查 $\beta$。对含直接声明集合 $S$ 的作用域体：先整体校验所有声明，仅快照 $\sigma|_S$（含缺失状态），再安装声明。退出（成功或异常）时对 $k \in S$ 恢复 $\sigma'[k] = \text{saved}[k]$，其余键保留 $\sigma_{\text{body}}[k]$。驱动、守护进程及 SQL `controller`/`trigger` 受保护引用（`flow_refs`）绝不允许被覆盖或遮蔽。 |
| **3. 矩阵入口** | 从左到右解析一次表头。字面 `<device>` 解析为注册表变量或 `@Reflex`（注册表优先；裸标量报错，须写 `$(alias)`）。字面 `<param>` 对驱动渲染标量值，对 `@Reflex` 保留字面形参名。拒绝重复的 `(device, param)`。确定设备首次出现顺序、计算 `active(d)`（设备是否存在非 `-` 非空源格），并将各列记忆源初始化为 `-`。 |
| **4. 行求值计划（原子）** | 在调用**任何**设备之前，在行入口存储 $\sigma$ 下从左到右求值整行。`-` 替换为该列记忆的原始源格并刷新记忆；仍为 `-` 时若 `active(d)` 为真则跳过，否则发 `0.0`。`?` 标记回显。`$ref=path` 立即冻结数组下标表达式。普通单元格求值得到参数。本阶段任意报错都不会发出本行的任何设备调用。 |
| **5. 派发与捕获** | 按设备首次出现顺序依次调用含参数、捕获或 `?` 的设备。驱动必须返回非空映射，若含 `result` 键则去空白后须为 `"OK"`。按列序应用冻结捕获（已有 `Number` 要求数值并保留 `precision`/`round`；已有 `Alias` 渲染标量或容器；`Struct` 写时复制替换已存在位置；未声明名按类型推断为 `Number` 或 `Alias`）。回执写入输出汇点，如标有 `?` 则回显，随后让出本行（yield）。 |
| **6. `@if` / `@while`** | `@if` 仅求值一次条件，为真时执行带作用域的子体。`@while` 每次回到循环头检查 $\beta$ 并重新求值条件，为真时进入全新作用域子体。再次进入矩阵时重新解析表头并清空 `-` 记忆。 |
| **7. `@Reflex` 调用** | 调用行求值完毕后，压入完整会话层与调用级回执汇点。先装局部默认值，再覆盖大小写敏感的实参。内部真实驱动回执同步写入外层输出并刷新 `sink.last`。返回或异常退出时恢复**整个**调用方存储（包括全局 `@Struct` 改动）。调用返回 `sink.last`（空体返回 `{"result":"OK"}`）且不重复计入 `outputs`；唯有调用处显式捕获列能写回调用方。 |
| **8. `@Parallel`** | 每个子分支在实时父层 $\sigma$ 上创建空覆盖层 $F_i$（读先查 $F_i$ 再落回 $\sigma$，写留在 $F_i$）。每轮按源码顺序轮询活动分支，每次推进至让出一行、结束或报错（内部 `@Reflex` 行也会让出）。若 `@while` 一次迭代中未发生让出，则在重新判断条件前让出一次，不产生回执。Python 入口 `Robot.run(..., parallel_yield="row")` 默认每行让出。解释器与 LLVM JIT 可显式选 `parallel_yield="action"`：若解析后的表头仅含 Reflex，且该行内部已让出过，则完成捕获、回显及预算检查后直接继续，不再为调用行额外让出。空调用未让出时、混合驱动表头仍保留行末让出。此选项独立于 `parallel_depth`，可提前分支提交时刻，不适用于独立导出。某分支结束时立即将 $F_i$ 合并入 $\sigma$（右覆盖），移除分支并继续。未结束分支间私有写入彼此隔离；长分支读取自身未写过的键时可看到已结束短分支提交的新值。任一分支出错即关闭所有挂起帧并丢弃未提交覆盖。 |

---

## 6. 资源上限与规范形式

### 硬性资源界限

| 资源项 | 上限 |
| --- | --- |
| 脚本 / Struct JSON / 累计 Include/Replay / 输出总字节预算 | 8 MiB |
| 输出回执条数 | 10,000 条真实驱动回执 |
| `Robot.run(..., parallel_wait="timer")`（解释器 / LLVM JIT，默认 `blocking`） | 仅供纯软件 Lua `Timer`。Parallel 内直接调用且无触发器、控制器和元数据引用时，累加本次 HAL `sleep_ms`，延后回执、捕获和同一行后续设备；Lua 函数本身同步返回，不能用于睡眠后有副作用的自定义 Timer。全部叶分支等待时按最近截止时间休眠；可取消。其他驱动、组外调用和独立导出保持同步。 |
| 源码块 / 执行 / Reflex / Struct JSON / Include/Replay 嵌套深度 | 32；默认 `parallel_depth="shared"`，执行与 Reflex 深度计入挂起分支 |
| `Robot.run(..., parallel_depth="path")`（解释器 / LLVM JIT 可选，非独立导出） | 执行和 Reflex 深度沿父路径继承，兄弟不累加。整次运行最多同时存活 64 个分支、256 个执行块（含挂起及根块）。新组创建前检查分支余额，动态进入块时检查块余额。错误不撤销已派发动作，不改变行轮转或合并顺序。 |
| 单表达式运算符与选择器总数 | 512（严格模式计入一元运算符） |
| 表达式括号或选择器链深度 | 128 |
| 单次受保护表达式求值步数 | 100,000 步 |
| 合并矩阵规模 | 20,000 行、200,000 格、`phase` $\in [-100\,000, +100\,000]$ |

### 规范化表示与内容摘要

- **源码冻结（`freeze_matrices`）：** 将展开树规范序列化、校验 8 MiB UTF-8 上限、重新解析并要求与原树结构相等（Agent 执行器借此防止审批与执行之间的 TOCTOU 文件替换）。
- **可执行规范摘要（`cir_sha256`）：** 对展开后程序的版本化 MT-CIR 序列化计算 SHA-256。注释、词元外空白及等价的 `@Include`/`@Replay` 拆分都归约为相同摘要；引号内空白、JSON 键序、设备顺序与行边界保持可观测且影响摘要。

相关源码实现：[`lexer.py`](../pymybot/compiler/lexer.py)、[`sema.py`](../pymybot/compiler/sema.py)、[`cir.py`](../pymybot/compiler/cir.py)、[`canonical.py`](../pymybot/compiler/canonical.py)、[`actions.py`](../pymybot/actions.py)。
