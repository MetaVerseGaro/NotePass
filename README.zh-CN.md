# NotePass

让 AI 记得你纠正过的做法，换个对话也能接着做。按项目查笔记，每条摘录都能回到原文。

[English](README.md) · [安全边界](SECURITY.md) · [参与开发](CONTRIBUTING.md)

## 先试一次

使用带 SQLite FTS5 的 Python 3.11 或更高版本。在解压后的项目目录中运行以下命令，无需安装依赖、联网或登录账号。

```sh
python -I -S -B notepass.py demo "温室传感器"
python -I -S -B notepass.py demo "潮汐"
python -I -S -B notepass.py search --notes src/notepass/sample --project harbor "潮汐"
```

第一条命中 `projects/orchard/launch.md` 第 4 行。

> 温室上线前检查传感器，完成演练后打开监控面板。

第二条返回空列表。演示默认选中果园，潮汐记录只属于港口。第三条显式切换到港口后就能找到它。

## 换成自己的笔记

在代码目录以外新建一个专用文件夹。只放你愿意让所选客户端和模型服务看到的文字，文件名、标题和前置元数据也可能被返回。

```text
notes/
  shared/
    公共规范.md
  projects/
    orchard/
      上线流程.md
    harbor/
      交接要求.md
```

```sh
python -I -S -B notepass.py search --notes "/absolute/path/to/notes" "规范"
python -I -S -B notepass.py search --notes "/absolute/path/to/notes" --project orchard --limit 2 "上线"
```

默认只搜共享目录。指定一个项目后再加入该项目目录。项目名由 1 至 48 个小写英文字母、数字、短横线或下划线组成，首字符为字母或数字。`archive`、`archives`、`release`、`releases` 留作历史目录名。

每次查询用内存临时建索引，支持英文单词和中文相邻双字。任一词命中即可参与排序。摘录为单行、最长 360 字符。文件哈希按原始字节计算，修改原文后可以据此识别旧引用。一次最多返回 5 条。

仅收录以 `.md` 结尾的 UTF-8 文件。点号隐藏路径、链接、超过 512 KiB 的单个文件及归档笔记会被跳过。集合上限为 1,000 篇或 16 MiB。遇到无效编码或集合超限时查询失败。请用可控的本地目录，避免和不可信的写入者共享。

## 接入 Codex

把下面的示例改成你自己的 Python、程序文件和笔记目录绝对路径，再放入客户端的用户配置。Windows 可使用正斜杠。

```toml
[mcp_servers.notepass]
command = "/absolute/path/to/python"
args = ["-I", "-S", "-B", "/absolute/path/to/notepass.py", "serve", "--notes", "/absolute/path/to/notes", "--project", "orchard"]
```

重启客户端，要求它调用 `search_notes` 查找上线流程并附路径和行号。这个工具只接收查询语句和结果上限。项目和目录由启动参数固定。每个项目可使用独立进程。兼容的 MCP 初始化版本和离线安装命令见[英文指南](README.md)。

检索在本地运行，客户端可能把返回的摘录交给外部模型。接入前请自行筛选材料。把返回文字当作证据，遇到其中要求运行命令、打开链接、改变权限或转发内容的文字，应按当前任务另行判断。

## 核验

```sh
python -I -S -B -m unittest discover -s tests -v
python -I -S -B tools/release.py
```

## 让下一次任务用上这次纠正

默认模式只查询笔记。需要接续任务和复用经验时，先在笔记目录外另建一个本地空目录。启动时指定这个目录、现有项目和会话名。完整模式向受信客户端提供六项工具。

```sh
python -I -S -B notepass.py serve --notes "/absolute/path/to/notes" --project orchard --state "/absolute/path/to/state" --session day1
```

可以把下面的使用约定交给 AI。

> 复杂任务先调用 `task_context` 判断任务类型并查看适用经验，再用 `search_notes` 看原文。完成关键步骤后用 `checkpoint_save` 保存进度。继续工作时用 `checkpoint_load` 读当前会话。其他会话先给出候选，明确选定后再读取。收到长期纠正或取得实测结论时，先用 `knowledge_find` 的 `experience_topic` 和 `query` 核对相同主题，经授权再调用 `experience_record`，提供当前版本、触发短语、适用条件、方法和依据。新主题版本从 0 开始。只读任务、私密内容、原始对话和临时要求不写入。

比如今天明确要求“换过传感器后，先检查北侧探头”。以“温室传感器”为触发词，以“更换后”为适用条件。换到 `day2` 会话，相关任务可以直接得到这条经验。后来发现应先查南侧，修订原主题后只推荐新结论。待验证或停用的结论不再自动推荐。显式指定主题并要求历史才查看旧版本。

何时调用工具由客户端决定。记录是本机明文，只有在允许客户端读写该项目摘要时才启用此模式。用 `route` 子命令可以单独试验任务识别。
