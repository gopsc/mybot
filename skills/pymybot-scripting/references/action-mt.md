# 动作脚本（.mt）

Source: [MT 形式规范](../../../docs/mt-formal-spec.zh-CN.md)、`pymybot/compiler/lexer.py`（分格）、`pymybot/matrix.py`（块与矩阵）、
`pymybot/expr.py`（表达式）、`pymybot/actions.py`（派发、捕获、控制块和 Reflex）、`pymybot/include.py`（文件展开）。
运行动作的命令见 [docs/cli.md](../../../docs/cli.md)。

`Robot.run` 和 `pymybot run` 默认使用严格的 LLVM 编译模式。派发前会检查展开后的整个脚本，
包括未调用的 Reflex 和条件为假的分支。缺少 `pymybot[compiler]` 或系统禁止 JIT 时会报错。
要直接解释执行，显式传 `backend="interpreter"` 或 `--backend interpreter`。
`auto` 只在 LLVM 不可用时回退，编译错误和执行错误均会直接报告。

## 1. 字符文法

```mt
# 井号到此行末是注释
@Action
relay0.test   timer-0.delay;      # 表头：变量.参数；空白分隔，';' 结行
          1              200;      # 数据行：空白分隔单元格
          2                 -;      # '-' 继承上一行同列
@
```

- 块写成 `@块名`，推荐独占一行，单独一行 `@` 闭块。
  命名块写 `@Reflex(name)` / `@Struct(name)` / `@GainGraph(name)` / `@GraphControl(name)`，名称必须紧贴括号，不能加空白。
- Action、Reflex 和控制块的 body 可混排纯矩阵与嵌套 Action/if/while/Parallel，按书写顺序执行；`@Parallel` 本身只接受显式子块。
  每个纯矩阵段有自己的表头。Reflex、GainGraph、GraphControl 定义仅限顶层；Alias/Vars/Struct 可在顶层和任意
  Action/控制块/Reflex body 中声明，块级作用域见第 6 节。
- **单元格以空白（空格/Tab/换行）分隔**，`;` 提交一行；一行可以跨多行书写，
  但惯例是一行一拍。空行（连续 `;` 无内容）被忽略。
- 每行单元格数必须等于表头列数。
- CRLF 与 LF 等价；脚本上限 8 MiB；块嵌套深度上限 32。
- 注释 `#` 可以出现在任何位置到行尾（也能结束块名）。
- 普通矩阵的分格发生在表达式解析之前。**双引号内的空格、Tab、`;` 和 `#` 不分割**：
  `$("hello world")`、`$("a;b#c")` 都是一个单元格；引号本身保留在单元格文本里，由
  表达式解析器在求值时去掉（`@Alias` / `@Vars` 的字面值不经过表达式解析，引号会作为
  文本保留）。引号必须在同一行闭合（字符串内需要换行时写 `\n`），未闭合会报
  `unterminated quoted string`。`$(...)`、`@if(...)` 和 `@while(...)` 的配对括号内可以使用
  空格、Tab 和换行。`$(n + 1)` 是一个单元格，`dev.$("axis" + i)` 是一列表头。
- `@Struct`、`@GainGraph` 和 `@GraphControl` 的块体整体按标准 JSON 解析，不分格、不按分号分行，JSON
  字符串中的空白、`#`、`;`、`@` 均保留，详见第 9 节。

## 2. @Action 动作块与矩阵

`@Action` 不再是只能容纳矩阵的叶子块：可直接写矩阵，也可混排嵌套 Action/if/while。
下列规则适用于所有动作 body 的纯矩阵段，嵌套不会改变其求值、派发或捕获顺序。

**表头**：每个单元格形如 `设备.参数`（表达式外恰好一个分隔点，两侧非空；设备名允许连字符，
与 SQL 里 name 列的值一致）。点号两侧可以分别用 `$(...)` 动态生成，如
`$(prefix+n).$(key)` 或 `$(cfg.device).$(cfg.parameter)`；`@Alias` 间接必须写成 `$(别名)`，
裸别名不再当作设备（`out.test` 报错，不会改成 `relay0`），参数名渲染为文本。表达式中的字段点号、
小数点不作为分隔符，因此 `dev.$(1.5)` 也可解析，
其参数名为文本 `"1.5"`，是否接受由驱动决定。同一 `(设备, 参数)` 解析结果不得重复。
每次派发矩阵时只解析一次表头；同一矩阵后续行的捕获不会改变目标设备或参数名，
循环下一次派发该矩阵时才会重新解析。
目标也可以是 `@Reflex(name)` 定义的反射名，写成 `反射名.形参名`；参数类型、局部作用域和返回捕获见第 7 节。

**数据行**每格取值（依序判定）：

| 形态 | 语义 |
| --- | --- |
| `-` | 继承上一行同列的原始单元格内容；未设值时的行为见下文 |
| `?` | 回显：本格不提供参数，设备仍被调用，结果 JSON 立即打印（CLI 中走 stderr，见下文） |
| `$(表达式)` | 传数字或文本。对象和数组作为驱动参数时转为紧凑 JSON，传给图时保留结构。禁止直接传布尔和 null |
| `$变量=字段.路径` | 捕获：不发送参数，从该设备本次结果中取字段（见第 5 节） |
| 数字字面量 | 十进制或 `0x` 十六进制，严格 Float64 解析 |
| 其他裸文本 | **报错**——文本必须写成 `$("...")` 字符串表达式，或通过 `$(别名)` 读取文本 |

`-` 继承表达式时会重新求值，继承捕获格时会再次调用并捕获，并非复用上次结果。
若设备在整张矩阵中有非 `-` 数据，尚无继承来源的参数会跳过；若该设备的所有数据格
都是 `-`，则每行仍以对应参数值 `0` 调用。继承只在本次矩阵派发内有效，不跨矩阵或循环轮次。
`?` 是回显格：本身不发送参数（同设备其他列照常发参并合并为一次调用），设备调用完成后
把结果表以一行紧凑 JSON 立即 `print`（CLI 把驱动 print 重定向到 stderr，不占用 stdout
的单行 JSON 结果通道），结果同时照常进入 `outputs`；只有标了
`?` 的设备列回显。`-` 可以继承 `?`，继承时再次调用并再次回显；`?` 也算该设备的非 `-` 数据。

**执行语义**（`actions.py` 的 `dispatch`）：

1. **整行先求值、后派发**：一行所有单元格先算完，捕获值对本行后续单元格不可见，
   从下一行/下一块开始可见。
2. 设备按**表头首次出现顺序串行** `play`；同设备多列合并为本行的一次调用，
   本行没有任何参数、没有捕获也没有 `?` 回显的设备跳过。一行不自带固定时长，节拍需由 Timer 等驱动提供。
3. 器件动作参数不得覆盖保留键：本设备元数据列名、`mode` / `result` / `message`、
   SQL trigger 变量名。
4. 每次调用的返回必须是**非空表**；若含 `result` 键，必须是去掉首尾空白后为 `"OK"`
   的字符串，否则执行失败。设备调用或捕获失败不会撤销此前已发生的调用，一行不是事务。
5. 脚本至少要有顶层 `@Action`、`@if` / `@while` 或 `@Parallel`；只有标量、Struct 或 Reflex
   定义不能单独运行。条件为假的控制块可以合法地不产生任何调用。

## 3. 表达式语言 `$(...)`

表达式使用有界解析器。标量包括数字（Float64）、文本和布尔值，没有隐式真值转换。
下表从高到低排列，同级二元运算符从左向右结合。

| 优先级 | 运算符 | 说明 |
| --- | --- | --- |
| 最高 | `.字段` `[下标]` | 读取对象字段或数组元素 |
| 一元 | `-` `!` `+` | 从右向左逐个检查，正负号只接受数字，`!` 只接受布尔 |
| 6 | `*` `/` `%` | 数字；除零/模零报错；`%` 为 C 语义 fmod |
| 5 | `+` `-` | 数字加减。`+` 的任一侧为文本时，另一侧的标量转成文本再拼接 |
| 4 | `<` `>` `<=` `>=` | 仅数字大小比较，不支持文本或布尔 |
| 3 | `==` `!=` | 同类型相等比较，支持数字、文本、布尔；跨类型报错 |
| 2 | `&&` | 布尔，惰性 |
| 1 | `\|\|` | 布尔，惰性 |

- 十进制数可以带 `e` 指数，十六进制数以 `0x` 或 `0X` 开头，可以带二进制指数 `p` 或 `P`。
  裸数值格和表达式采用相同的有限 Float64 解析规则。`$(0x1.8p+2 + 1)` 的值为 `7`。
- 字符串用双引号括起，支持 `\n \t \r \\ \"` 转义。拼接时数字按 `.15g` 格式化，布尔转为
  小写文本。`$("ok=" + true)` 得到 `"ok=true"`，`$(false + "!")` 得到 `"false!"`。
  拼接结果按 UTF-8 计算不得超过 8 MiB。`true + 1`、`true + false` 以及容器或 null 参与的拼接均报错。
- 标识符解析：`@Vars` → 数字，`@Alias` → 文本，`@Struct` → JSON 值；Struct 支持
  `.字段`、`[下标表达式]` 逐层访问。对象和数组的传参规则见第 2 节。
  不能直接访问驱动或 `设备.字段`，需先捕获结果。标识符只能含字母、数字、下划线且不能
  以数字开头，连字符会被当作减号；不支持对象的 `["键"]` 访问。
- `true` 和 `false` 是区分大小写的布尔字面量。它们不能用作变量名、捕获目标的根名或 Reflex
  形参名。仍可读取 `cfg.true`、`cfg.false` 等 JSON 字段。
- `a < b == c > d` 等价于 `(a < b) == (c > d)`。单个 `=` 不是运算符。
  检查区间请写 `1 < x && x < 3`，`1 < x < 3` 会把布尔值与数字比较而报错。
- 前缀不会按奇偶抵消类型错误。`!!true` 有效，`!!1`、`+"text"` 和 `--"text"` 均报错。
- 限额：单表达式的一元、二元运算符与字段/下标访问合计 ≤512，括号/下标嵌套及访问链深度 ≤128；
  数值结果必须有限。Struct JSON 自身另有 32 层深度限制。
- 条件必须得到布尔值，`@if(1)` 不合法；动作表头或数据单元格的 `$(...)` 产生布尔即报错。

## 4. 控制块 @if / @while

左括号紧跟 `@if` 或 `@while`。条件内允许空白，例如 `@if(cfg.tag == "a b" && true)`。

```mt
@Vars
name value;
count 0;
@
@while(count < 3)
r.value;
$(count);
$count=reading;
@
```

- `@if(条件)` 为真时执行子块；`@while(条件)` 循环执行子块（含空体死循环防护——
  预算耗尽会打断）。
- 控制块**体内直接写矩阵**即隐式子 Action（如上：`r.value` 是隐式表头，
  其后每行是数据行），也可混排显式 `@Action`、`@if` 或 `@while`；四种 if/while 相互嵌套组合均支持，
  与 Action、Reflex body 一样按书写顺序执行。嵌套块后的矩阵段必须重新写表头，`-` 不跨段继承。
- 外层条件为假时，整个 body 都跳过，内层条件也不求值；后续兄弟块继续执行。
  `if` 只在进入时判断一次，`while` 每轮开始前重新判断；内层循环重新进入时也使用当前捕获值。
- Action/控制块和 Reflex body 内均可声明 Alias/Vars/Struct；声明在进入该 body 时统一注册，
  退出（含异常/取消）恢复，内层可遮蔽外层同名声明（第 6 节）。Reflex 定义仍只能顶层。
  循环变量的更新靠**捕获**：上例 `$count=reading` 把 `r` 本次结果的 `reading`
  字段写回 `count`，下一轮条件立即用新值（捕获从下一行/下一块起可见，见第 5 节）。
- 嵌套不会重置超时、取消或输出预算，空体死循环也会被预算打断；块嵌套仍最多 32 层。

以下需要 Relay 经 `controller` 转发给软件 Timer 的结构（原示例资产 `robots/relay-test.sql`
已迁出仓库；可用 `pymybot new NAME` 生成可运行骨架后扩展，或按 `references/structure-sql.md`
自建），仅调用软件 Timer，不访问物理硬件。
它展示 `if → while → if/Action → Reflex 调用`，回执中的 `slept` 依次为 `1、2、3`：

```mt
@Vars
name value;
count 0;
@
@Reflex(step)
timer-0.delay;
$(value);
@
@if(count==0)
@while(count<3)
@if(count<2)
step.value step.capture;
$(count+1) $count=slept;
@
@Action
step.value step.capture;
$(count+1) $count=slept;
@
@
@
```

第二轮内层 `if(count<2)` 为假，但同层 Action 仍执行，将 `count` 更新为 3 后退出循环。
Reflex 内部变量不会泄漏；这里通过调用处的 `step.capture` 显式更新外层循环变量。

### @Parallel 协作式并行块

`@Parallel` 的 body 放若干**子块**（`@Action`、`@if`、`@while` 或嵌套 `@Parallel`），执行器
按**行**轮转推进：每轮按书写顺序让每个还没结束的分支各跑一步，全部结束后才继续后面的块。
它不是线程，也没有抢占——任何时刻仍然只有一个分支在跑。

```mt
@Parallel
@Action
relay0.test;
1;
3;
@
@Action
relay1.test;
2;
4;
@
@
```

执行顺序是 `relay0(1) → relay1(2) → relay0(3) → relay1(4)`；不加 `@Parallel` 时是
`relay0(1) → relay0(3) → relay1(2) → relay1(4)`。

- **一步 = 矩阵的一行**：该行所有设备调用完成、捕获写回之后才算一步。分支里的 `@while`
  每轮只推进一行，所以两条循环会真正交替前进，而不是一条跑完再跑另一条：
  ```mt
  @Vars
  name value;
  i 0;
  j 0;
  @

  @Parallel
  @Action
  @while(i<20)
  leg_a.A dummy.echo dummy.grab;
  $(40+i) $(i+1) $i=echo;
  @
  @
  @Action
  @while(j<20)
  leg_b.A dummy.echo dummy.grab;
  $(90-j) $(j+1) $j=echo;
  @
  @
  @
  ```
  （`dummy` 只是"会回显参数的软件驱动"，见结构脚本里的 `CREATE TABLE dummy (name String);`。）
- **Reflex 调用也按行交错**：`f.x` 表头调用一次 Reflex 时，体内每派发完一行就让出一次，
  所以两个分支各自调用 Reflex（甚至同一个 Reflex）时，两条循环同样交替推进。Reflex 的
  参数、局部变量和内部捕获本来就在调用级作用域里，交错不会串。
- **分支之间变量隔离**：每个分支跑在自己的变量视图里——读穿透到外层，写留在分支内，
  整个分支结束后才按**完成顺序**合并回外层（后完成的覆盖先完成的）。两个仍在运行的分支互相看不到对方的未合并写入；短分支结束并合并后，长分支读取自己尚未写过的名字，会看到外层的新值。
- **顺序确定**：轮转顺序固定为书写顺序，`outputs` 回执也可复现。
- 短的分支结束后自动退出轮转；`@Parallel` 不能直接带自己的矩阵行（会报错）。
- 预算、取消、超时和输出限额与顺序执行共用，不会因为并行而重置；任何一个分支抛错都会
  终止整个 run。嵌套深度与 Action/控制块共用同一个上限（32）：挂起的分支本身也占一层，
  33 个同时挂起的分支就会触顶，Reflex 调用里的挂起同理。

## 5. 捕获 `$变量=字段.路径`

捕获格写在**数据行**里、对齐到要捕获的那个设备的列（表头格必须是 `设备.参数`，
不能放捕获格）：

```mt
@Action
th0.T;
$t=T;
@
```

- 数据格 `$t=T`：`th0` 本行不收动作参数（仍会被调用一次），其结果表的 `T`
  字段捕获为变量 `t`。路径支持点分多级（`a.b.c`），每段必须存在且父级是表。
- 同一行既要发参数又要捕获：加一列**同设备的另一参数**，如
  `th0.T th0.settle` 配数据行 `$(25) $t=T`——`th0` 收到 `T=25` 调用一次，
  捕获读的是**结果表**里的 `T`（回读值），不是发出的参数。
- 数值捕获自动成为 `@Vars` 型标量，文本捕获成为 `@Alias` 型；
  已存在的 `@Vars` 目标必须捕获到数值字段；不能捕获进驱动/daemon 变量。
- object/array 捕获到 `@Alias`（或未声明目标）时序列化为紧凑 JSON 文本；
  捕获到已声明的 Struct 时保留 JSON 类型。未声明目标不会自动成为 Struct。
- 布尔字段可捕获到已声明的 `@Alias`（可来自 SQL 结构或 MT），保存为文本
  `"true"` / `"false"`；也可捕获到已声明的 Struct 整值或成员，保留 JSON 布尔类型。
  未声明目标无法推断布尔类型，`@Vars` 目标也不接受布尔。
- Struct 捕获目标可写 `$state=payload`、`$state.count=count`、`$state.points[i].x=x`；
  右侧仍是驱动结果的点分字段路径。赋值规则见第 9 节。
- 设备带 controller 链时，捕获的是链路最终返回的结果。例如 Relay 转发到 Timer 后，
  可捕获 `slept`；不是直接读取 Relay 的中间结果。捕获字段不存在时，设备调用已经发生。
- Reflex 内部的所有捕获（含外层 Struct 写入）仅在本次调用内可见；向调用者写回须使用
  外层反射捕获列，读取最后一次内部器件结果，详见第 7 节。

## 6. 标量声明 @Alias / @Vars 与块级作用域

```mt
@Vars
name value precision;
level 2;
ratio 2.3456 2;
@
@Alias
name alias;
output relay0;
@
```

- `@Vars` 必须有 `name` / `value` 列；`@Alias` 必须有 `name` / `alias` 列。
- `@Alias` 只经表达式和动作设备位的 `$(别名)` 生效；把别名裸写在设备位（如 `out.test`）会报错，
  不会隐式改成别名指向的器件。
- **顶层声明**（直接写在脚本最外层）属于整次 `Robot.run`：执行任何动作前统一注册，
  写在动作块后面也会提前生效，它们不是顺序赋值语句。
- `@Alias` / `@Vars` / `@Struct` 也可以直接声明在任意 `@Action` / `@if` / `@while` /
  `@Reflex` body 中。每个 body 是块级词法作用域：进入时先注册该 body 的直接子声明，
  再按书写顺序执行；正常结束、异常或取消退出时只恢复本 body 声明的名字。
  对其他名字的捕获不随块退出回滚。
- 内层块可遮蔽外层同名 `Alias` / `Vars` / `Struct`；同一 body 内重复声明同名仍报错。
  driver、Daemon 和 SQL controller/trigger 引用不可被块级声明遮蔽。
  顶层 `@Alias` 可临时覆盖同名 Alias/Vars；顶层 `@Vars` 不得与结构变量同名。
- 块级声明遮蔽 Struct 后，表达式和捕获按当前可见变量的类型解释；退出块恢复外层 Struct。
- `@Vars` 的 `value` 若为 `$(...)`，每次读取都重新求值，可引用数值型 `@Vars` 或 Struct
  的数值成员，最终必须得到数值，不能引用 Alias。不能用重复声明或 `$(i+1)` 数据格来赋值，
  循环更新可通过捕获完成。
- `@Vars` 可选 `precision` 列（0..15）：只影响该变量渲染为器件动作参数/捕获文本时的小数位，
  不改变表达式内部的浮点计算，也不把传给 Reflex 的数字参数转成文本；缺省仍使用 `.15g`。
  `precision` 必须是非负整数，非法值在注册阶段报错。`@Alias` 不支持该列。
- `@Vars` 可选 `round` 列（0..15）：把数值本身四舍五入到该小数位，`0` 表示取整。
  它改变的是值，所以表达式、Reflex 参数和器件参数都用舍入后的数；与只改渲染的 `precision`
  相互独立，可同时使用。`round` 必须是非负整数，非法值在注册阶段报错；`@Alias` 不支持该列。
- 这里的会话指**一次 `Robot.run`**：顶层声明和捕获在成功或失败退出时恢复进入前的标量覆盖层；
  Reflex 的默认值、参数及内部捕获有更短的生命周期，在每次调用退出时即恢复。
  块级声明按上述作用域在块退出时恢复。变量恢复不会重置 Lua 驱动状态或撤销设备动作，
  也不会把捕获值保留到下一次 `run`。
- SQL 结构也支持 Alias/Vars（见 `references/structure-sql.md` 第 6 节），但它们属于
  Robot 结构；MT 声明和捕获属于本次运行或块/调用的临时覆盖层，生命周期不同。

## 7. @Reflex(name) 命名动作块与调用

`@Reflex(name)` 是**独立的顶层命名块**，名称须符合 `[A-Za-z_][A-Za-z_0-9-]*`，没有 `name` 列。
同一脚本可声明多个不同名字，与其他 Reflex、图或控制器重名均报错；定义可在调用之后，但不能嵌在 Action、控制块或另一个 Reflex 内。
声明本身不执行；在 MT 中用 `reflexName.varName` 动作表头调用。由结构 SQL 的 `INCLUDE` 导入后，还能作为普通 `Daemon` 的无参 `target`。块体直接采用与 Action 相同的矩阵，
也可按顺序混排嵌套 `@Action` / `@if` / `@while`；Action 本身同样支持这些嵌套。

形参**按调用处表头写的名字**绑定，大小写敏感：体内 `$(ST)` 只匹配调用处写的 `反射名.ST`，
写成 `反射名.st` 是另一个名字，即使二者只差大小写。体内引用未绑定的名字时，派发该行会报
`Hardware variable '<名字>' is not defined`，消息带上 Reflex 名和本次绑定的实参名；存在仅大小写
不同的实参时，会同时给出两种改法（改调用写法，或改体内引用）。

**BREAKING**：MT `@Trigger` 的解析与执行已移除，旧的无名 `@Reflex` 定义表也不兼容，均在 parse 阶段拒绝。
SQL 结构中的 `trigger` 列、引用保护及触发机制完全保留，与此变更无关。

以下同样需要 Relay→Timer 转发结构（示例资产已迁出仓库，用 `pymybot new NAME` 生成骨架
或自建，见第 4 节），由 Relay 转发给 Timer：

```mt
@Reflex(alarm)
@Vars
name value;
delay 1;
@
@Alias
name alias;
output relay0;
@
output.test;
$(delay);
@Action
@if(delay>0)
output.test output.capture;
$(delay+1) $delay=slept;
@
@
@
@Action
alarm.delay alarm.capture;
2 $last=slept;
4 $last=slept;
@
```

实参覆盖局部默认的 `delay=1`，依次产生 `slept=2、3、4、5`；调用者的 `last` 最终为 5。
内部 `$delay=slept` 只更新本次调用的临时数值，`output` 别名和内部捕获均不泄漏到调用者。

### 普通动作调用 `reflexName.varName`

- 目标支持 `$(...)` 动态表头；`@Alias` 间接必须写成 `$(别名)`（裸别名报错），和器件一致。
  registry 中已有变量优先于同名 Reflex；反射不是 SQL 器件，不会出现在硬件清单里。
- `varName` 是反射内的临时变量/别名名，无需预先声明，必须符合 `[A-Za-z_][A-Za-z_0-9]*`。
  字面参数名不会因外层同名 Alias/Vars 改成其值；动态参数名显式写 `alarm.$(key)`。
- 数据格按普通 Action 规则求值：数值绑定为临时 `Vars`，文本绑定为临时 `Alias`；
  `2` 和 `$(1+1)` 可参与内部算术，`$("2")` 仍是文本，布尔不能作为动作参数。
  数字参数不会因外层 `Vars.precision` 变成文本，保留原始数值；直接传给器件的现有 precision 规则不变。
- 同一行中，同一反射的多列合成一次调用。整行先求值，再按表头首次出现顺序串行派发；
  反射块体执行完毕才继续下一个目标。`-` 使用普通 Action 继承语义，内部继承每次调用重新开始。
- `f.capture` 对齐 `$value=字段` 时只捕获，**不发送 `capture` 形参**；捕获列本身即可触发调用。
  不需要参数也不捕获时，可用表头 `f.unused`、数据格 `0` 调用，`unused` 只是未使用的普通形参；
  没有特殊预留的 `call` 接口。

### 调用局部默认值与捕获

- `@Alias` / `@Vars` / `@Struct` 可直接声明在 Reflex **根 body**，也可声明在其中的 Action
  或控制块内；每次调用先建立根 body 的局部默认值，再绑定实参，实参按类型覆盖同名默认值。
  嵌套 body 的声明按第 6 节的块级作用域处理。
- 局部声明与参数可临时覆盖外层已有 Alias/Vars/Struct，但不能覆盖 driver、Daemon 或 SQL
  controller/trigger 受保护引用。未传参数时使用局部默认值，否则读取外层可见值；求值到未定义名字时报错，不补零。
  临时数值和别名允许通过后续捕获更新，仍遵守第 5 节的类型规则。
- **所有内部 capture 都只在本次调用内可见**，不论目标是形参、新名字、已有标量，还是外层全局 Struct 的整值或成员。
  正常结束、失败或取消都会恢复调用前的变量层；新捕获名也随调用移除。变量恢复不撤销已发生的器件动作。
- 写回调用者必须由外层捕获列显式完成，例如 `f.capture` 配 `$state.login=status`，读取本次调用
  **最后一次内部实际器件调用的结果**，不是内部局部变量。没有实际调用时返回 `{"result":"OK"}`，不向 `outputs` 添加项目。
  有实际调用时 `outputs` 仍是内部器件回执的平铺序列，不额外重复一份 Reflex 回执。
- Action、控制块和 Reflex body 中均可通过表头调用其他 Reflex 或递归调用自身，但不能嵌套声明 Reflex。
  每一层调用的 Alias/Vars、参数和 capture 独立隔离；内层结束恢复外层调用的局部状态，内层结果也须显式捕获才能写回。
  嵌套调用最多 32 层，与 Action/控制块的组合嵌套也受执行深度限制，`@Parallel` 里同时
  挂起的兄弟调用也计入这 32 层（限的是同时存在的层数，不是单个分支的深度）；共用执行
  预算、取消信号和输出限额，不会因递归重置预算。

例如把反射的最终回执用于调用者的循环条件：

```mt
@Vars
name value;
count 0;
@
@Reflex(step)
relay0.test;
$(delay+1);
@
@while(count<3)
step.delay step.capture;
$(count) $count=slept;
@
```

这里 `step.capture` 不传形参，显式把 `slept=1、2、3` 写回调用者的 `count`。

## 8. @Include / @Merge / @Replay 复用

```mt
@Include
path;
common/head.mt;
@

@Merge
path    phase;
frag/beep.mt  5;
@

@Replay
path;
actions/walk.mt;
@
```

- `@Include`：列只允许 `path`。**复制**被引文件的块序列到当前位置，可导入顶层
  `@Reflex(name)`、`@GainGraph(name)` 和 `@GraphControl(name)` 定义；只能出现在最外层，不能放进任何 body。
  只能引用**动作脚本所在目录内**的相对 `.mt` 路径（拒绝绝对路径、`..`、反斜杠、冒号、
  软链/junction）；循环引用报错，非递归重复复制合法，但复制后定义重名仍报错。
  Include 和 Merge 的相对路径始终以声明该指令的文件所在目录为基准；被 Include 的块保留此来源，包括 body 内的局部 Merge。
- 被 Include 的文件解析失败时，默认只报文件名和行号（避免把文件内容带进错误信息）；
  需要完整解析原因时设环境变量 `MYBOT_INCLUDE_DETAIL=1` 再跑一次。
- 文件名以 `_` 开头的 `.mt` 视为**片段**（只供 `@Include`/`@Merge`/`@Replay` 引用）：仍然能被引用和
  按路径运行，但不会出现在 agent 的脚本清单（`list_action_scripts` 和项目清单）里，
  避免模型把内部片段当成入口脚本直接调用。
- `@Replay`：展开阶段把目标 `.mt` 的块序列原地内联，列只允许 `path`。目标任意层级允许
  可执行块（`@Action`/`@if`/`@while`/`@Parallel`）和声明（`@Alias`/`@Vars`/`@Struct`）；
  Reflex、图和控制器定义、`@Include`/`@Merge`/`@Replay` 及空文件都拒绝。目标顶层声明只在被重放文件
  自己的词法作用域生效（展开为隐式 `@Action` 作用域）：期间遮蔽外层同名变量，退出恢复，
  不影响调用方；未声明的外层变量捕获仍按普通词法规则写回。可用于顶层或任意可执行 body，
  共享调用处词法作用域与捕获；不能直接作为 `@Parallel` 子块（包进 `@Action`）。路径表达式/
  沙箱/相对声明文件目录/共享限额与 Include 相同，重复引用会重复复制。
- 顶层 `@Merge`：列允许 `path` 与可选 `phase`（整数，行相位偏移，不是时间或并行执行）。
  从片段合并 `@Alias` / `@Vars` / `@Action`，并保留 `@Struct(name)` 声明
  （片段里只允许这些块加顶层 `@Merge` 引用，Reflex、图和控制器定义应使用 Include 导入）：
  - 父脚本显式声明的同名标量覆盖子片段定义；两个兄弟片段的同名标量若没有父级定义覆盖，
    会报重复错误，不是后出现者覆盖前者；Struct 不应用该覆盖规则，同名声明在运行前注册时拒绝；
  - 纯矩阵 Action 按列拼接、按 `phase` 对齐行；两个待合并矩阵的设备表头标识重复即报错；
    含嵌套 Action/if/while 的动作块不能参与横向合并；
  - 缺行补 `-`：前部等待首个有效值，尾部则继承并重复调用，不代表停止；
  - 负相位会丢弃片段前部数据行并告警，丢掉全部行则报错；首次引入 Action 且尚无
    主矩阵时，该片段的 `phase` 不生效；
  - 主脚本和各片段分别只取第一张 `@Action`，后续 Action 丢弃并告警。
- `path` 支持文本表达式 `$(...)`，在展开阶段一次性求值，结果必须是文本，并继续走上面的
  相对路径/沙箱检查。可用值只有：
  - 顶层 `@Include` / 顶层 `@Replay`：**声明该指令的文件**顶层 `@Alias` 字面量，以及会话绑定；
  - 顶层/局部 `@Merge` 与 body 内的局部 `@Replay`：Include 拼接完成后主脚本与被 Include 文件的
    顶层 `@Alias` 字面量，以及会话绑定。
  会话绑定指 `--var` / `--var-env` 和智能体 `run_action_script` 的 `vars`，同名时覆盖
  `@Alias`。`@Vars`（含数字）、`@Struct`、块内局部声明、Merge 片段自己声明的 `@Alias`
  都不可见——否则片段可以选择它自己的来源，展开就不再是一次性的静态改写。
  展开发生在审批和冻结之前，冻结快照里已是解析后的字面路径；需要按运行状态选择片段时，
  用 `@if` 分支分别 Include/Merge/Replay 两个片段，而不是让路径依赖运行期变量。
- `*.once.mt`：顶层 Merge 引用树中，同一解析后的文件路径只合并一次；普通 `.mt`
  重复引用或形成环会报错。Include 不适用 once 语义，重复引用仍会重复复制。
- **Action / Reflex / 控制块 body 内的局部 @Merge**：指令必须位于要合并的纯矩阵**之前**，
  只并入其后的该矩阵，不合并前一张表，也不能横向合并嵌套 Action/控制块。
  片段只能包含纯矩阵，不能含声明、嵌套动作块或 Include/Merge；同样只允许 `path`/`phase` 列，
  不采用顶层 Merge 引用树的 once 去重机制。
- 智能体执行前仍沿用原有的脚本冻结顺序，保留命名定义及嵌套结构，不另设 Reflex 执行阶段。
- 限额：Include/Merge/Replay 合计 ≤32 个引用项、深度 ≤32、累计读取 ≤8 MiB；
  两矩阵合并输出 ≤20000 数据行 / ≤200000 数据格。

## 9. JSON 结构变量 @Struct(name)

`@Struct(name)` 声明本次运行内可变的 JSON 变量，块体是一个完整 JSON 值，**不是矩阵**。
以下完整示例同样只需上述 Relay→Timer 软件结构（示例资产已迁出仓库，自建或用
`pymybot new NAME` 骨架扩展），无需物理设备：

```mt
@Struct(state)
{
  "count": 0,
  "points": [{"x": 10, "y": 20}],
  "enabled": true,
  "note": "空白、#、;、@ 在 JSON 字符串中原样保留"
}
@
@while(state.enabled&&state.count<3)
@Action
relay0.test relay0.capture;
$(state.count+1) $state.count=slept;
@
@
@Action
relay0.test relay0.capture;
$(state.points[0].x) $state.points[0].x=slept;
@
```

该例依次返回 `slept=1、2、3、10`，运行结束后 `state` 被移除。

### 声明与读取

- 名称必须符合 `[A-Za-z_][A-Za-z_0-9]*`，例如 `@Struct(state)`；名称内不允许连字符。
  可直接声明在顶层或任意 Action/控制块/Reflex body；顶层声明与顶层 Alias/Vars 一样在动作
  开始前统一注册，块级声明按第 6 节进入/退出作用域。同一作用域内不能重复声明同名 Struct；
  内层块可以遮蔽外层同名变量。
- 声明行可带 `#` 尾随注释；JSON 块体从下一行开始，支持 object、array、字符串、数值、
  布尔和 null，用独占一行的 `@` 结束。JSON 后不加 `;`，块体不允许注释、尾逗号、
  重复对象键、NaN/Infinity 或非有限数值。
  JSON 字符串使用标准 JSON 转义，与 MT 表达式字符串的转义集合不同。
- `$(state.count)` 读取 object 字段；`$(state.points[0].x)` 读取嵌套字段。
  `.字段` 仅查 JSON 对象键，不访问 Python 属性；字段名使用标识符语法。
- 数组从 **0** 开始，支持 `[i]`、`[i+1]` 等下标表达式；下标须为非负有限整数值，
  布尔、小数、负数、字符串和越界下标均报错。访问缺失字段或对错误类型取字段/下标也报错。
- object、array、null 可存储、捕获和用于逐层访问。object/array 作为表达式最终结果时
  可以直接传给图和控制器（第 11 节）。普通设备参数与 Alias 捕获按紧凑 JSON 序列化；仍不能参与算术/逻辑/
  比较运算。逐层选出的数值/文本可用于动作参数，布尔可用于 `@if` / `@while` 条件；
  单独的 null 不能作为表达式最终结果。Struct 不是设备，不能直接作为 Action 的调用目标。
- 序列化不排序键，顺序沿用 Struct JSON 或驱动结果；单个序列化结果仍受 8 MiB 上限约束。
- Struct/object/array 作为设备名、动态参数名或 Reflex 实参会报错，
  需先选到文本字段。

直接作为文本参数：

```mt
@Struct(state)
{"note":"hi","point":{"x":1}}
@
@Action
dev.text dev.text2 dev.note;
$(state) $(state.point) $(state.note);
@
```

三列分别收到完整 JSON、`point` 的 JSON 文本和字段 `note` 的文本 `hi`。

### 捕获赋值

| 目标写法 | 含义 |
| --- | --- |
| `$state=payload` | 用驱动结果中的 `payload` 整体替换已声明的 Struct |
| `$state.count=count` | 替换已存在的 object 字段 |
| `$state.points[0]=point` | 替换已存在的 array 元素 |
| `$state.points[i].x=x` | 替换数组元素中的字段，下标可以是表达式 |

同一捕获路径也可指向 `@Alias`：`$out=payload` 把 object/array 序列化为紧凑 JSON 文本，
`$out=payload.note` 取字段；未声明目标同样按文本创建 Alias，不会自动创建 Struct。

- 赋值可改变整值、字段或元素的 JSON 类型，但必须保持为合法、有界的 JSON 值。
  不隐式创建字段、不扩展数组；必须先声明 Struct，不能通过捕获自动推断出一个结构变量。
- 与其他捕获一样，先完成本行全部参数和目标下标的求值，再调用设备并依次写入结果。
  本行前面的捕获不会改变本行已计算的参数或下标，下一行或下一块才使用新值。
- 赋值使用独立的新值，不修改此前返回的驱动回执。目标路径错误时，设备调用可能已经发生，
  报错不会撤销硬件副作用。
- Struct 声明及赋值最多在本次 `Robot.run` 内生效，正常或异常结束都会恢复进入前的变量层。
  Reflex 内即使捕获到全局 Struct 的整值或成员，也仅在本次调用内可见，调用结束或失败即恢复；
  向调用者写回须使用外层 `f.capture` 捕获最后一次内部器件结果（第 7 节）。
  块级 Alias/Vars/Struct 声明与 Reflex 参数可临时遮蔽外层 Struct，退出即恢复；
  顶层同名声明与 CLI `--var` 仍不能替换已声明的 Struct。
- Include 和顶层 Merge 保留原始 JSON 语义，智能体执行前冻结脚本时同样保留；任何 body 内的
  局部 Merge 片段都不能包含 Struct 声明。Struct 同名声明不采用 Merge 的标量覆盖规则。
- 单个 Struct 的规范 JSON 序列化最多 8 MiB，值嵌套深度最多 32；捕获赋值也受这些限制。

## 10. Camera 通用动作

Camera 示例动作脚本（原 `scripts/Camera.mt`，示例资产已迁出仓库，需自建或在
`pymybot new NAME` 骨架上扩展）抓取一帧并返回图片。默认目标变量是 `cam`；其他名称用
`--var cameraVar=<name>`（或智能体 `run_action_script` 的 `vars={"cameraVar": "..."}`）覆盖，
命令形态如下：

```sh
pymybot run --robot robots/camwin.sql --input scripts/Camera.mt --allow-hardware
pymybot run --robot robots/camwin.sql --input scripts/Camera.mt --allow-hardware --var cameraVar=cam0
```

Windows 结构（原示例 `robots/camwin.sql`，同样已迁出仓库）声明 DirectShow 设备序号，
0 为第一个摄像头。文件图片源在 SQL 中声明 `src` 并给 `--camera-src-dir`，不需要 `--allow-hardware`。

## 11. 增益图与闭环控制 · Gain graphs and closed-loop control

### 简体中文

用顶层 `@GainGraph(name)` 声明网络，用 `@GraphControl(name)` 声明采样控制器。块体各为一个严格 JSON 对象，单独一行 `@` 结束。可用 `@Include` 或结构 SQL 的 `INCLUDE 'library.mt';` 导入。两类名称均不可遮蔽设备、守护进程或流引用。

1. 把传感器数据存入 `@Struct`。复数写成 `[实部,虚部]`，四元数按 `[w,x,y,z]` 排列。图的 `obs` 接受按节点顺序排列的数组或以节点名为键的对象。测量值已在世界坐标系时传 `in_world=1`。
2. 在一个动作行捕获 `states` 或 `q`，下一行再用于控制。整行在派发前求值。示例中的 `frame` 是已声明的 Struct，`net` 是复数图，`steer` 是平面控制器。
3. 先检查 `all_participated` 再使用要求全员参与的结果。即使没有输出也可捕获字段。只有 `?` 或声明中的 `"trace":true` 消耗回执额度。并行分支首次调用时复制引擎状态，完成时提交，本次运行结束后清空。
4. 运行前用 `pymybot check` 检查增益平衡、根可达性、非周期性和截止时间。姿态控制须区分 Z 向上的 ZYX 腕关节与机体系角速度。平面编队采用 Y 向上的场景，偏航角使用弧度。

详见[语法与参数](../../../docs/mt-formal-spec.zh-CN.md)、[抛光](../../../demos/sim_polishing/README.zh-CN.md)、[编队](../../../demos/sim_formation/README.zh-CN.md)和 [SQL 驱动](../../../demos/graph_drivers/README.zh-CN.md)。

```mt
@Action
net.obs net.out net.full;
$(frame.obs) $frame.goals=states $frame.ready=all_participated;
@
@if(frame.ready)
  @Action
  steer.states steer.pose steer.node steer.out;
  $(frame.goals) $(frame.pose) 0 $frame.vx=vx;
  @
@
```

### English

Declare the network with `@GainGraph(name)` and the sampled controller with `@GraphControl(name)`. Each is a top-level JSON object terminated by an `@` line. Import them with MT `@Include` or SQL `INCLUDE 'library.mt';`. Choose names distinct from Reflexes, devices, daemons and flow references.

1. Store readings in a Struct. Use `[real,imaginary]` for a complex value and `[w,x,y,z]` for an attitude. Supply `obs` as an array in node order or an object keyed by node ID. Use `in_world=1` for measurements already in world coordinates.
2. Capture `states` or `q` into a Struct and use it on a later row. All cells are evaluated before dispatch. The example above assumes a Struct named `frame`, a complex graph named `net` and a planar controller named `steer`.
3. Check `all_participated` before acting on a frame that requires every source. Captures work even when silent. Only `?` or `"trace":true` charges the receipt budget. Parallel branches copy an engine on first use and publish its state on completion. Run exit clears all engines.
4. Run `pymybot check` to validate balance, root reachability, aperiodicity and deadlines. Distinguish Z-up ZYX wrist rates from body rates. The Y-up formation scene uses radians for yaw.

See the [language reference](../../../docs/mt-formal-spec.md), [polishing](../../../demos/sim_polishing/README.md), [formation](../../../demos/sim_formation/README.md) and [SQL drivers](../../../demos/graph_drivers/README.md).
