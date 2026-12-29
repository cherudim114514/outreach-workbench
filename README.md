# 开发信工作台 0.1.12

Windows x64 桌面应用。业务员可以在同一窗口浏览 BrokerBin、导入报价和联系人、预览合并后的开发信，并在确认后安排发送和核对回信。

## 选择成品

| 用途 | 文件 | 新建发件身份时默认选择 |
| --- | --- | --- |
| 个人试用 | [全功能试用包](dist/OutreachWorkbench-Trial-0.1.12.exe) | 个人 QQ 邮箱 |
| 业务使用 | [正式安装包](dist/OutreachWorkbench-Setup-0.1.12.exe) | 阿里企业邮箱 |

**两个版本都能真实发信。** 只体验界面时，在「报价与联系人」选择「用示例体验」。示例只供预览。配置本人邮箱时，左侧「业务邮箱」里的「登录邮箱并检查连接」只检查连接，不会发送邮件。两版的账户和队列相互独立。

程序依赖 Microsoft Edge WebView2 运行时。两个成品均未进行代码签名，下载后可用 PowerShell 的 `Get-FileHash .\dist\*.exe -Algorithm SHA256` 与 [发布校验值](dist/SHA256SUMS.txt) 核对。

[操作与升级说明](使用说明.md) · [原版验收记录](验收记录.md)

## 本版范围

- 左侧「内置浏览器」提供 BrokerBin 会员登录和网页浏览。此版本尚未实现从真实会员站自动获取客户。联系人可通过导入自有表格录入。
- `outreach/` 包含业务逻辑、界面和虚构示例。`packaging/` 包含构建脚本和 Windows 启动器。`tests/` 包含测试、模拟服务和原版验收摘要。
- 本仓库只保存这个版本的程序、成品和相关材料。客户名单、历史报价、邮箱凭据、浏览器数据、发送台账和旧版程序均未收录。发布回归记录中的本机用户临时目录已替换为通用路径。

## 开发与复验

直接使用上面的成品无需自行构建。重新打包前请阅读 [构建脚本](packaging/build.py)。它使用 Windows 的 .NET Framework 编译器、指定版本的 WebView2 SDK 和从 `../开发信群发独立程序/dist/OutreachWorkbench-Setup-0.1.7.exe` 校验后提取的 Python 运行环境。该旧包未随仓库分发。

在 Windows 上，用成品内含的 Python 环境，从仓库根目录执行以下离线回归命令。使用系统 Python 时需准备相同的依赖，包括 `tzdata` 时区数据。

```powershell
python -B -X utf8 -m unittest discover -s tests -v
```

完整验收还涉及 Playwright、Edge、模拟邮箱依赖及本地历史回放资料，详见[验收记录](验收记录.md)。单独克隆仓库无法复现依赖这些外部资料的测试。请勿将真实业务数据或授权码提交至仓库。
