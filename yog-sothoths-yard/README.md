# 犹格索托斯的庭院：大模型自动游玩

让大模型自己玩《犹格索托斯的庭院》。它通过游戏内插件读界面文字、按按钮，不用看图找坐标。打到过结局“大啖食粮之刻”（第 48 周）。

存档是隔离的：启动时临时改掉游戏的存档目录名，模型只写 `Bone Nai1`，不碰你的 `Bone Nail`。

## 安装

1. 按 [llm-desk](../llm-desk/) 的说明装好 Python 环境，设好模型接口。
2. 在游戏目录安装 [MelonLoader](https://github.com/LavaGang/MelonLoader) 0.7.5（x64），启动一次游戏，让它生成程序集，然后退出。
3. 编译插件：

   ```powershell
   $game = "C:\Program Files (x86)\Steam\steamapps\common\Yog-Sothoth's Yard"
   dotnet build -c Release mod "-p:GameDir=$game"
   dotnet build -c Release logic "-p:GameDir=$game"
   ```

## 使用

在本目录运行，Python 用 llm-desk 的那一份：

```powershell
$py = "..\llm-desk\.venv\Scripts\python.exe"
& $py tools\yog.py start     # 备份存档、装插件、开游戏
& $py tools\driver.py        # 让模型开始打，游戏关掉就停
& $py tools\yog.py stop      # 关游戏，还原安装目录
```

想接着自己的进度打，先把 `%USERPROFILE%\AppData\LocalLow\Bone Nail` 复制一份，改名为 `Bone Nai1`。

## 限制

- 适用 Steam build 24329824。
- 装着插件时从 Steam 正常启动，游戏会自动退出，这是为了保护你的存档。自己玩之前删掉游戏目录里的 `Mods\YogCtl.dll`。
- 会解锁 Steam 成就。
- 整理成这一版后，没有重新编译插件，也没有再进游戏跑过。

[经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- [MelonLoader](https://github.com/LavaGang/MelonLoader)（Apache-2.0），自己安装。
