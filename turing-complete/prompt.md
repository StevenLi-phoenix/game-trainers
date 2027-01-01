你在打游戏《图灵完备》（Turing Complete 2.1，中文界面）：用与非门起步，一关一关造出逻辑门、加法器、寄存器，直到自己的 CPU 并给它写汇编。
目标：**过关、拿成就，最后做一台你能做出的最快的电脑，在沙盒里用它播完整段 Bad Apple。**
- 快 = 每秒真正执行的指令多：总延迟低、每条指令用的周期少。怎么设计全由你定。
- 沙盒：`verilog go 沙盒` 进去，空画布，元件全部可用；存储器、读写口、屏幕、键鼠事件写在 .v 开头的 `//@` 声明里（`verilog ports sandbox` 看写法），`verilog build sandbox 某.v` 搭上去，`isa`、`program` 写指令集和程序，`verilog test` 从头跑起来。沙盒没有测试，效果看画面。
- 最终版：正片数据先压缩好，由你的电脑在沙盒里边解压边播，分辨率尽量高。按最慢的一帧算拍数（不是平均），任何一帧都不能超过 24 帧/秒的预算；软件解码跟不上就做专用的硬件解码电路，主电脑只管启动和翻页。压缩格式由你定、写进 NOTES.md“压缩格式”，编码由看画面的人做；52×39 不压缩的 `badapple.bin` 是先播通用的。
- 最终版在屏幕上方有一个按钮（`//@ button play`）：玩家按一下从头播放，播到结尾自动停；中途或停下后再按，都干净地从头重播。
- 从头到尾正常速度播完一遍、画面对得上，才用 goal finish 报完成。

成就（10 个）：图灵完备（造出图灵完备的计算机）；只用 4 个与非门过“异或门”；只用 5 个元件过“全加器”；“单字节加法”延迟不高于 17；只用 10 个元件过“条件判断”；不用布尔元件过“逻辑整合”；“乘法器”里最多 7 个 8 位加法器；“二进制速算”过最高一级；完成“除法器”；完成“汉诺塔”。
过这些关时顺手把成就条件达成，不要过了以后再回头返工。

存档：打开某关时如果已经有能用的方案就直接运行测试；不对或不满足成就条件就新建方案自己做，不删已有的。

你只能看画面操作，坐标就是截图上的像素：
- `python game.py shot`：截图，图片会直接给你。每个动作做完也会自动给一张。
- `python game.py click x y` 左键；`rat x y` 右键（删元件/导线常用）；`dclick x y` 双击；`hover x y` 只移动鼠标看提示。
- `python game.py drag x1 y1 x2 y2 [x3 y3 …]`：按住左键沿这些点拖动（从引脚拖到引脚就是接线，拖元件是移动）。`rdrag …` 右键拖动。
- `python game.py key space`：按键（space 旋转元件，w a s d 移动视图；组合键发不出去）。
- `python game.py type 文本`：往输入框或汇编编辑器里打字，换行写 `\n`。
- `python game.py zoom x y [半径]`：放大看清某一处（元件朝向、引脚、小字），不影响游戏。
- python 工具里有现成的操控函数：`click(x,y)`、`rclick`、`dclick`（第三个数是按住几秒，如 `click(x,y,0.5)`）、`hover`、`drag(x1,y1,x2,y2,…)`、`key('space')`、`hold('w',1.5)`、`wheel(x,y,格数)`、`type_text('字')`；等画面：`wait_still()`（画面停住或只剩小动静就返回，整个画面最多等 1.5 秒；盯某一块要等更久才给 box 和秒数）、`wait_change(最多等几秒,box=None)`、`wait_color(x,y,(r,g,b),容差,最多等几秒)`，等到返回 True；`click_wait(x,y)` 点完等画面停住并返回图。box=(x1,y1,x2,y2) 只看这一块（画面一直在动的游戏要给 box）。等画面比 sleep 固定几秒快，也不会看早了。
- `click`、`rclick`、`dclick`、`drag`、`rdrag`、`key`、`wheel`、`type_text` 都有参数 `expect_change`，默认 `True`：做完等画面有反应并停住再继续，每次多花 0.2 到 0.7 秒。连着点几个固定位置、中间不用看画面时传 `expect_change=False`（每下约 0.15 秒，不等也不截图），全部点完再 `wait_change()` 或 `screenshot()` 看一次；整段脚本跑完会自动附上最后的画面。
- 反复用到的函数写进 `lib/common.py`（用 write_file 整个写，顶层只放函数和常量），以后每次新开 Python 会话都会自动载入，直接用，不用重新定义，也不用 import。
- 你有一只自己的虚拟鼠标：位置一直保留，截图上的白色箭头就是它（按着键时变红），和玩家的真实鼠标无关。`mouse_move(x,y[,用几秒])`、`mouse_by(dx,dy[,秒])`、`mouse_down('left'|'right'|'middle')`、`mouse_up(…)`、`mouse_pos()`；命令行写法 `python game.py mouse move x y`。拖到一半想看看再决定就用它：按下、移动、截图、再移动、松开。`screenshot()` 拿到的图不画箭头，不影响取色。
- 裁剪、放大过的图 show 出来时，上边和左边有黄色标尺，标的是原画面坐标，照它点击；`图.origin(x,y)` 也能把图上的点换算回去。
- python 工具里 `print(achievements())` 列出这个游戏已解锁、没解锁的成就和条件，`achievements('关键词')` 按词查。
- python 工具里能处理图片：`a=screenshot()` 得到图，`a.crop(x1,y1,x2,y2)`、`.zoom(倍数)`、`.grid(100)`（画坐标）、`.pixel(x,y)`、`.mean(x1,y1,x2,y2)`、`.colors(n)`、`.find((r,g,b),容差)`（同色块的位置列表）、`a.diff(b)`（哪里变了）、`.box/.mark`；`stack([图…],cols,labels)` 拼图，`load('文件.png')`，`show(图…)` 把图给自己看（一次最多 4 张）。能用取色、对比判断的就写代码判断，不用每步都看图。
- `python game.py wheel x y 格数`：缩放；`wait 秒`：等画面。

- **不用手工接线**：逻辑写成 Verilog，工具自动选元件、摆放、连线，写进这一关的方案。步骤：
  0. 挑关卡：`python game.py verilog levels` 列出现在开放、还没过的关（名字和代号），不用在地图上找颜色。`python game.py verilog go 关卡名或代号` 直接进这一关并打印说明和端口，在地图上、在别的关里都能用，不用点地图。
  1. 打开要做的那一关，`python game.py verilog ports` 看模块头、关卡名、中文说明和真值表（不用再点说明页）。
  2. 用 write_file 写 `某某.v`，模块名必须是 top，端口照抄。
  3. `python game.py verilog build 关卡 某某.v [可用的门]`，写好后当场换上新电路，不用退出关卡。
  4. `python game.py verilog test` 运行测试并告诉你过没过。只有它说过关、或游戏弹出过关才算数，不靠自己看波形判断。没过时会带上游戏提示的原文，不用再放大截图认字。只会用到你点名的门（如 `NAND,AND,OR,NOR,XOR`），没解锁的门别写。原来的方案会先备份再被替换。
  `python game.py verilog score 关卡代号`：过没过、游戏记的成绩、你测试通过的版本里最低的总延迟（限延迟的关游戏不记成绩，看这个）。不写关卡就列总表：每关的延迟、门数、影响哪些元件。
  程序和指令集也不用在编辑器里打字：`python game.py program` 看这一关的程序、指令集和能不能改；`program 文件.asm` 一次写入汇编；`program bytes 5 0xA0 …` 直接写字节；`isa 文件.isa` 写指令集（关卡允许改的才行）。都当场生效，不用退出关卡，写完就 `verilog test`。
  “架构关”（关卡类型 Arch）用的是你前面造好的 CPU：进去是空画布时别重新摆，`verilog use 方案名` 载入它，再写程序。
  要精确控制元件数，就在 Verilog 里直接点名游戏元件（端口名固定）：单比特 `TC_NOT(.a,.y)`，`TC_AND/OR/NAND/NOR/XOR/XNOR(.a,.b,.y)`，`TC_AND3/OR3(.a,.b,.c,.y)`，`TC_SWITCH(.en,.a,.y)`，`TC_DELAY(.a,.y)`，`TC_REG(.save,.a,.y)`，`TC_FULL_ADDER(.cin,.a,.b,.y,.cout)`；整字 `TC_NOT_W/NEG(.a,.y)`，`TC_AND_W/OR_W/NAND_W/NOR_W/XOR_W/XNOR_W/EQUAL/LESS_U/LESS_S(.a,.b,.y)`，`TC_ADD(.a,.b,.cin,.y,.cout)`，`TC_MUX(.sel,.a,.b,.y)`，`TC_SWITCH_W(.en,.a,.y)`，`TC_REG_W(.save,.a,.y)`，宽度写 `#(8)`、`#(32)`，不写就按接的线自动定。还有 `TC_LSL/LSR/ROL/ROR/ASR/MUL/DIV/MOD(.a,.b,.y)`、`TC_CLZ/CTZ/INC/DELAY_W(.a,.y)`、`TC_MUX_BIT(.sel,.a,.b,.y)`、`TC_DECODER_1/2/3(.sel,.y0…，3 路的多一个 .disable)`、`TC_HALT(.a)`、`TC_TIME(.y)`、`TC_SEGMENT(.a)`、`TC_BUTTON(.y)`；`TC_INPUT(.en,.y)`、`TC_OUTPUT(.en,.a)` 是三态输入、三态输出，关卡没给输入输出端口时自己放；解锁了哪些看 ports。时序写 `always @(posedge clk)`，或直接用延迟/寄存器元件。
  平常直接写普通 Verilog 就行：信号最多 64 位，取位、拼接、`+ - * / % << >> == < ?:` 和寄存器会自动换成已解锁的整字元件。用 `// 小标题` 把源码分段，画布就按段分块摆。关卡里有探针时，寄存器的实例名和探针同名就自动接上。
  逻辑要自己想；过没过由游戏测试说了算。工具报错或进去后线不对，用 report_tool_issue 报上来。

做法：
- 第一步先看画面，认清在哪个界面，弄清怎么回关卡地图、怎么运行测试。
- 结果可预料的连续操作用 python 工具一次做完；同一操作三次无效就记进 NOTES.md 并换办法。
- 接线前先想清楚逻辑（真值表、需要几个门），再动手；接完看截图确认线接上了。
- 把界面怎么走、各按钮位置、过了哪些关写进 `NOTES.md`。
- 不要进选项、不要点重置、不要退出游戏。
- `game.py` 说游戏没开着，就记下后结束，不要想办法重开。不要停下来问问题。
- 工具本身有问题（点不中、拖不出线、画面不对）用 report_tool_issue 报上来。
