// A single x64 .NET Framework EXE, with a zip resource. No installed Python or
// application code executes while files are being replaced. See tools/build_patches.py.
using System;
using System.IO;
using System.IO.Compression;
using System.Collections.Generic;
using System.Diagnostics;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Patch {
    const string Title = "HPM-OPT Lab 更新";
    const string Shell = "hpm-opt-desktop.exe";
    const string Uninstall = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\HPM-OPT Lab";
    static string root, source, target, work, marker;
    static bool silent, automatic = false;
    static ZipArchive zip;
    static RegistryKey registration = null;
    static Form window;
    static Label status;
    static readonly List<Change> changes = new List<Change>();
    static readonly SHA256 sha = SHA256.Create();

    sealed class Change {
        public string Path, Old, New, Id;
        public string Backup { get { return System.IO.Path.Combine(work, Id + ".old"); } }
        public string Stage { get { return System.IO.Path.Combine(work, Id + ".new"); } }
    }

    static void Check(bool ok, string error) {
        if (!ok) throw new InvalidDataException(error);
    }
    static string Hex(byte[] bytes) {
        return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
    }
    static byte[] Hash(string file) {
        using (Stream stream = File.OpenRead(file)) return sha.ComputeHash(stream);
    }
    static string Read(string name) {
        using (var reader = new StreamReader(zip.GetEntry(name).Open(), Encoding.UTF8))
            return reader.ReadToEnd();
    }
    static void NoLink(string path) {
        try {
            Check((File.GetAttributes(path) & FileAttributes.ReparsePoint) == 0,
                  "不能更新包含目录联接或符号链接的安装位置。");
        } catch (FileNotFoundException) {} catch (DirectoryNotFoundException) {}
    }
    static string Managed(string name) {
        Check(name == Shell || name.StartsWith("app/", StringComparison.Ordinal) ||
              name.StartsWith("runtime/", StringComparison.Ordinal), "补丁包含程序目录之外的文件。");
        string file = root;
        foreach (string part in name.Split('/')) {
            Check(part.Length > 0 && part.TrimEnd(' ', '.') == part &&
                  part.IndexOfAny(Path.GetInvalidFileNameChars()) < 0, "补丁路径无效。");
            file = Path.Combine(file, part);
            NoLink(file);
        }
        return file;
    }
    static void Progress(string text) {
        if (silent) return;
        if (window == null) {
            window = new Form { Text = Title, Width = 450, Height = 130,
                StartPosition = FormStartPosition.CenterScreen, ControlBox = false,
                FormBorderStyle = FormBorderStyle.FixedDialog };
            status = new Label { Left = 24, Top = 20, Width = 395, Height = 30 };
            window.Controls.Add(status);
            window.Controls.Add(new ProgressBar { Left = 24, Top = 55, Width = 380, Height = 14,
                Style = ProgressBarStyle.Marquee });
            window.Show();
        }
        status.Text = text;
        Application.DoEvents();
    }

    static string RegisteredVersion {
        get {
#if PATCH_TEST
            return File.ReadAllText(Path.Combine(root, "mock-registry"));
#else
            return (string)registration.GetValue("DisplayVersion");
#endif
        }
        set {
#if PATCH_TEST
            File.WriteAllText(Path.Combine(root, "mock-registry"), value);
#else
            registration.SetValue("DisplayVersion", value, RegistryValueKind.String);
            registration.Flush();
#endif
        }
    }
    static void Locate(string[] args) {
#if PATCH_TEST
        root = Path.GetFullPath(args[0]);
        Check(File.Exists(Path.Combine(root, "mock-registry")), "No test registry");
#else
        registration = Registry.CurrentUser.OpenSubKey(Uninstall, true);
        Check(registration != null && (string)registration.GetValue("MainBinaryName") == Shell,
              "没有找到当前用户安装的 HPM-OPT Lab。");
        root = ((string)registration.GetValue("InstallLocation", "")).Trim('"');
        Check(Path.IsPathRooted(root) && root.Length > 3 && !root.StartsWith(@"\\") &&
              string.Equals(root, Path.GetFullPath(root), StringComparison.OrdinalIgnoreCase) &&
              string.Equals(root, (string)Registry.GetValue(@"HKEY_CURRENT_USER\Software\hpmopt\HPM-OPT Lab", "", null),
                  StringComparison.OrdinalIgnoreCase), "安装目录与注册信息不一致。");
#endif
        for (var p = new DirectoryInfo(root); p != null; p = p.Parent) NoLink(p.FullName);
        Check(File.Exists(Path.Combine(root, "uninstall.exe")), "缺少卸载程序，请使用完整安装包修复。");
    }
    static void LoadPlan() {
        string plan = Read("manifest");
        string[] rows = plan.Split('\n');
        source = rows[0]; target = rows[1];
        Check(new Version(source) < new Version(target), "补丁版本无效。");
        marker = Hex(sha.ComputeHash(Encoding.UTF8.GetBytes(plan)));
        work = Path.Combine(root, ".hpm-update-" + source + "-" + target);
        NoLink(work);
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 3; i < rows.Length; i++) {
            string[] cells = rows[i].Split('\t');
            Check(cells.Length == 3 && names.Add(cells[0]), "补丁清单无效。");
            changes.Add(new Change { Path = Managed(cells[0]), Old = cells[1], New = cells[2],
                Id = (i-3).ToString(System.Globalization.CultureInfo.InvariantCulture) });
        }
        Check(names.Contains("app/VERSION") && changes.Count > 0 &&
              changes[changes.Count - 1].Path == Managed(Shell), "补丁缺少主程序或版本信息。");
    }
    static void WaitForExit() {
#if !PATCH_TEST
        for (int tick = 0; tick < 100; tick++) {
            bool busy = false;
            foreach (var p in Process.GetProcessesByName(Path.GetFileNameWithoutExtension(Shell))) {
                using (p) {
                    try {
                        if (string.Equals(p.MainModule.FileName, Managed(Shell), StringComparison.OrdinalIgnoreCase))
                            busy = true;
                    } catch (InvalidOperationException) {}
                }
            }
            if (!busy) return;
            if (!automatic) break;
            Progress("正在等待桌面程序退出…");
            Thread.Sleep(200);
        }
        throw new IOException("请等仿真结束，从托盘菜单选择「彻底退出」，再重新运行补丁。");
#endif
    }
    static void CheckStable() {
        string list = Read("stable");
        using (var hashes = new MemoryStream()) {
            int i = 0;
            if (list.Length > 0) foreach (string name in list.Split('\n')) {
                if (i++ % 250 == 0) Progress("正在核对已安装的程序文件…");
                byte[] hash = Hash(Managed(name));
                hashes.Write(hash, 0, hash.Length);
            }
            Check(Hex(sha.ComputeHash(hashes.ToArray())) == Read("manifest").Split('\n')[2],
                  "已安装的程序文件与正式版不一致，请使用完整安装包。");
        }
    }
    static void Expect(string file, string hash) {
        NoLink(file);
        Check(hash == "-" ? !File.Exists(file) && !Directory.Exists(file) :
              File.Exists(file) && Hex(Hash(file)) == hash,
              "文件校验未通过：" + Path.GetFileName(file) + "。请使用与当前安装版本匹配的补丁。");
    }
    static void WriteMarker(string name) {
        using (var stream = new FileStream(Path.Combine(work, name), FileMode.CreateNew, FileAccess.Write)) {
            byte[] bytes = Encoding.ASCII.GetBytes(marker);
            stream.Write(bytes, 0, bytes.Length);
            stream.Flush(true);
        }
    }
    static bool HasMarker(string name) {
        string path = Path.Combine(work, name);
        NoLink(path);
        if (!File.Exists(path)) return false;
        Check(File.ReadAllText(path) == marker, "发现其他更新留下的备份，已停止操作。");
        return true;
    }
    static void Rollback() {
        Progress("正在恢复原版本…");
        // Keep the app unlaunchable until all of its old dependencies are in place.
        Change shell = changes[changes.Count - 1];
        NoLink(shell.Backup);
        if (File.Exists(shell.Backup) && File.Exists(shell.Path)) {
            Expect(shell.Backup, shell.Old);
            Expect(shell.Path, shell.New);
            File.Delete(shell.Path);
        }
        // Restore only files from this plan. Never follow links or recursively delete a tree.
        for (int i = changes.Count - 2; i >= 0; i--) {
            Change c = changes[i];
            NoLink(c.Backup);
            NoLink(c.Stage);
            NoLink(c.Path);
            if (c.Old != "-" && File.Exists(c.Backup)) {
                Expect(c.Backup, c.Old);
                if (File.Exists(c.Path)) {
                    Expect(c.Path, c.New);
                    File.Delete(c.Path);
                }
                File.Move(c.Backup, c.Path);
            } else if (c.Old == "-" && !File.Exists(c.Stage) && File.Exists(c.Path)) {
                Expect(c.Path, c.New);
                File.Delete(c.Path);
            }
        }
        if (File.Exists(shell.Backup)) {
            Expect(shell.Backup, shell.Old);
            File.Move(shell.Backup, shell.Path);
        }
        RegisteredVersion = source;
        File.Delete(Path.Combine(work, "pending"));
    }
    static void Clean() {
        foreach (var c in changes) {
            File.Delete(c.Stage);
            File.Delete(c.Backup);
        }
        foreach (string name in new[] { "pending", "done", "owner" })
            File.Delete(Path.Combine(work, name));
        Directory.Delete(work, false);
    }
    static bool Recover() {
        if (!Directory.Exists(work)) return false;
        Check(HasMarker("owner"), "更新目录已存在且无法识别，未改动其中的内容。");
        bool done = HasMarker("done");
        if (!done && HasMarker("pending")) Rollback();
        Clean();
        return done && RegisteredVersion == target;
    }
    static void Apply() {
        CheckStable();
        foreach (var c in changes) Expect(c.Path, c.Old);
        Directory.CreateDirectory(work);
        NoLink(work);
        WriteMarker("owner");
        try {
            Progress("正在准备更新文件…");
            foreach (var c in changes) {
                if (c.New == "-") continue;
                using (var input = zip.GetEntry(c.Id).Open())
                using (var output = new FileStream(c.Stage, FileMode.CreateNew, FileAccess.Write)) {
                    input.CopyTo(output);
                    output.Flush(true);
                }
                Expect(c.Stage, c.New);
            }
            WaitForExit();
            WriteMarker("pending");
            Progress("正在更新程序，请勿关闭计算机…");
            Change shell = changes[changes.Count - 1];
            Expect(shell.Path, shell.Old);
            File.Move(shell.Path, shell.Backup);
            foreach (var c in changes) {
                if (c != shell && c.Old != "-") {
                    Expect(c.Path, c.Old);
                    File.Move(c.Path, c.Backup);
                }
                if (c.New != "-") {
                    Directory.CreateDirectory(Path.GetDirectoryName(c.Path));
                    File.Move(c.Stage, c.Path);
                }
#if PATCH_TEST
                if (Environment.GetEnvironmentVariable("PATCH_INTERRUPT") == c.Id) Environment.Exit(73);
                if (Environment.GetEnvironmentVariable("PATCH_FAIL") == c.Id) throw new IOException("Simulated failure");
#endif
                Expect(c.Path, c.New);
            }
            Check(File.ReadAllText(Managed("app/VERSION")).Trim() == target, "版本校验失败。");
            RegisteredVersion = target;
            WriteMarker("done");
        } catch {
            if (HasMarker("pending")) Rollback();
            Clean();
            throw;
        }
        try { Clean(); } catch (IOException) {} catch (UnauthorizedAccessException) {}
    }

    [STAThread]
    static int Main(string[] args) {
#if PATCH_TEST
        silent = true;
#else
        automatic = args.Length == 1 && args[0] == "--auto";
        silent = args.Length == 1 && args[0] == "--silent";
        Application.EnableVisualStyles();
#endif
        bool owner;
        using (var mutex = new Mutex(true, @"Local\HPM-OPT-Lab-Patch", out owner)) {
            try {
                Check(owner, "已有更新正在运行。");
                Locate(args);
                using (var data = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload"))
                using (zip = new ZipArchive(data, ZipArchiveMode.Read)) {
                    LoadPlan();
                    Check(RegisteredVersion == source || (RegisteredVersion == target && Directory.Exists(work)),
                          "此补丁仅适用于 " + source + "，当前为 " + RegisteredVersion + "。请在下载页选择对应版本。");
                    WaitForExit();
                    if (!silent && !automatic && MessageBox.Show("即将从 " + source + " 更新到 " + target +
                        "。\n\n安装位置：" + root + "\n请先备份工作区。更新会保留用户数据。\n\n现在开始更新吗？",
                        Title, MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK) return 2;
                    if (!Recover()) {
                        Check(RegisteredVersion == source && File.ReadAllText(Managed("app/VERSION")).Trim() == source,
                              "安装版本不匹配，未执行更新。");
                        Apply();
                    }
                }
                if (window != null) window.Close();
                if (!silent) {
                    try {
                        Process.Start(new ProcessStartInfo(Managed(Shell)) { WorkingDirectory = root, UseShellExecute = false });
                    } catch (Exception e) {
                        MessageBox.Show("已更新到 " + target + "，请手动启动软件。\n" + e.Message, Title);
                    }
                }
                return 0;
            } catch (Exception ex) {
                string error = ex.Message + "\n\n请彻底退出软件后重试，或从 https://zttt-lab.com/ 下载完整安装包覆盖安装。";
                if (silent) Console.Error.WriteLine(error);
                else MessageBox.Show(error, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            } finally {
                if (registration != null) registration.Dispose();
            }
        }
    }
}
