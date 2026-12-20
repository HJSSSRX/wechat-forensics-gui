// 微信取证分析系统 - Windows 启动器（WinExe）
//
// 作用：
//   * 以图形子系统程序（WinExe）作为产品入口，用户看到的是产品名和产品图标，
//     而不是一个黑色控制台窗口或 .bat 脚本；
//   * 定位安装目录内的 runtime\pythonw.exe 与 workbench_app.py（新版四区工作台），设置工作目录后启动；
//   * 原样转发命令行参数（如 --page overview、--show-images）；
//   * 启动失败 / 程序异常退出时，用中文 MessageBox 给出可操作的提示，并写入
//     audit\launcher.log；
//   * 启动期间持有一个命名 Mutex，供安装程序 / 卸载程序的 AppMutex 检测“程序正在运行”。
//
// 编译方式见同目录 build_launcher.ps1（使用 Windows 自带的 .NET Framework 4.x csc.exe）。
// 兼容 C# 5 语法（.NET Framework 4.0 的 csc.exe）。

using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace WeChatForensicsLauncher
{
    internal static class Program
    {
        private const string AppTitle = "微信取证分析系统";

        // 必须与 installer\wechat_forensics.iss 中的 AppMutex 保持一致。
        private const string AppMutexName = "WeChatForensicsAnalysisSystem_AppMutex";

        private static string _baseDir = "";
        private static string _logPath = "";

        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                _baseDir = ResolveBaseDir();
                _logPath = Path.Combine(_baseDir, "audit", "launcher.log");

                string entry = Path.Combine(_baseDir, "workbench_app.py");
                if (!File.Exists(entry))
                {
                    return Fail(
                        "找不到程序入口文件：\n" + entry + "\n\n" +
                        "安装可能不完整。请重新运行安装程序，选择“修复”或覆盖安装。", 2);
                }

                string runtimeDir = Path.Combine(_baseDir, "runtime");
                string pythonw = Path.Combine(runtimeDir, "pythonw.exe");
                string python = Path.Combine(runtimeDir, "python.exe");
                string py = File.Exists(pythonw) ? pythonw : (File.Exists(python) ? python : null);
                if (py == null)
                {
                    return Fail(
                        "找不到内置 Python 运行时：\n" + pythonw + "\n\n" +
                        "请重新运行安装程序修复安装（不要只单独复制本启动器）。", 2);
                }

                Mutex appMutex = null;
                Process proc = null;
                try
                {
                    // 只创建句柄，不获取所有权；安装/卸载程序通过 AppMutex 检测它是否存在。
                    try
                    {
                        appMutex = new Mutex(false, AppMutexName);
                    }
                    catch
                    {
                        appMutex = null;
                    }

                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = py;
                    psi.Arguments = BuildArguments(entry, args);
                    psi.WorkingDirectory = _baseDir;
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.ErrorDialog = false;

                    // 隔离内置运行时，避免外部 Python 环境变量干扰。
                    psi.EnvironmentVariables.Remove("PYTHONHOME");
                    psi.EnvironmentVariables.Remove("PYTHONPATH");
                    psi.EnvironmentVariables.Remove("PYTHONSTARTUP");
                    psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
                    // 与 app\task_dialog.py 对子进程的设置保持一致，避免中文日志乱码。
                    psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                    psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

                    // 某些受限环境通过 DetectorsAppHealth 兼容层继承给子进程，
                    // 会让普通进程枚举看不到微信。启动器只清掉这一种兼容层。
                    if (psi.EnvironmentVariables.ContainsKey("__COMPAT_LAYER"))
                    {
                        string compat = psi.EnvironmentVariables["__COMPAT_LAYER"];
                        if (compat != null &&
                            compat.IndexOf("DetectorsAppHealth", StringComparison.OrdinalIgnoreCase) >= 0)
                        {
                            psi.EnvironmentVariables.Remove("__COMPAT_LAYER");
                        }
                    }

                    Log("启动：" + py + " " + BuildArguments(entry, args));
                    proc = Process.Start(psi);
                    if (proc == null)
                    {
                        return Fail(
                            "无法启动内置 Python 运行时。\n\n" +
                            "请重新运行安装程序修复安装；若仍失败，请检查安全软件是否拦截了安装目录。", 2);
                    }

                    proc.WaitForExit();
                    int exitCode = proc.ExitCode;
                    Log("程序退出，退出码=" + exitCode.ToString());
                    if (exitCode != 0)
                    {
                        ShowError(
                            "程序运行结束，但返回了错误（退出码 " + exitCode.ToString() + "）。\n\n" +
                            "可能原因：内置运行环境不完整、必要组件被安全软件拦截，或程序内部出错。\n\n" +
                            "建议：\n" +
                            "  1. 重新运行安装程序覆盖安装（不会删除报告、案件和密钥数据）；\n" +
                            "  2. 检查杀毒软件是否隔离了安装目录内的文件，并把安装目录加入白名单；\n" +
                            "  3. 查看日志目录：\n     " + Path.Combine(_baseDir, "audit"));
                    }
                    return exitCode;
                }
                catch (Exception ex)
                {
                    return Fail(
                        "启动失败：" + ex.Message + "\n\n" +
                        "请重新运行安装程序修复安装；若仍失败，请查看日志：\n" +
                        Path.Combine(_baseDir, "audit"), 1);
                }
                finally
                {
                    if (proc != null)
                    {
                        try { proc.Dispose(); } catch { }
                    }
                    if (appMutex != null)
                    {
                        try { appMutex.Dispose(); } catch { }
                    }
                }
            }
            catch (Exception ex)
            {
                return Fail(
                    "启动器遇到未预期的错误：" + ex.Message + "\n\n" +
                    "请重新运行安装程序修复安装。", 1);
            }
        }

        private static string ResolveBaseDir()
        {
            string dir = AppDomain.CurrentDomain.BaseDirectory;
            if (string.IsNullOrEmpty(dir))
            {
                dir = Path.GetDirectoryName(Application.ExecutablePath);
            }
            string full = Path.GetFullPath(dir);
            if (full.Length > 3)
            {
                full = full.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            }
            return full;
        }

        // 按 Windows/CRT 规则给单个参数加引号，确保含空格、引号、结尾反斜杠的参数原样到达 Python。
        private static string QuoteArg(string arg)
        {
            if (arg == null)
            {
                arg = "";
            }
            bool needQuote = arg.Length == 0 || arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) >= 0;
            if (!needQuote)
            {
                return arg;
            }
            StringBuilder sb = new StringBuilder();
            sb.Append('"');
            int backslashes = 0;
            for (int i = 0; i < arg.Length; i++)
            {
                char c = arg[i];
                if (c == '\\')
                {
                    backslashes++;
                    sb.Append(c);
                }
                else if (c == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    sb.Append('"');
                    backslashes = 0;
                }
                else
                {
                    backslashes = 0;
                    sb.Append(c);
                }
            }
            // 结尾反斜杠要加倍，避免把收尾引号转义掉。
            sb.Append('\\', backslashes * 2);
            sb.Append('"');
            return sb.ToString();
        }

        private static string BuildArguments(string entry, string[] args)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append(QuoteArg(entry));
            if (args != null)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    sb.Append(' ');
                    sb.Append(QuoteArg(args[i]));
                }
            }
            return sb.ToString();
        }

        private static int Fail(string message, int exitCode)
        {
            ShowError(message);
            return exitCode;
        }

        private static void ShowError(string message)
        {
            Log("错误：" + message.Replace("\r", " ").Replace("\n", " | "));
            try
            {
                MessageBox.Show(
                    message,
                    AppTitle,
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error,
                    MessageBoxDefaultButton.Button1);
            }
            catch
            {
                // 极少数无交互桌面场景下 MessageBox 也可能失败，此时只写日志。
            }
        }

        private static void Log(string text)
        {
            try
            {
                string dir = Path.GetDirectoryName(_logPath);
                if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                {
                    Directory.CreateDirectory(dir);
                }
                string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  [launcher] " + text + Environment.NewLine;
                File.AppendAllText(_logPath, line, new UTF8Encoding(false));
            }
            catch
            {
                // 日志失败不影响启动。
            }
        }
    }
}
