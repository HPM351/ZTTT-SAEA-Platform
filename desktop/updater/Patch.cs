// A single x64 .NET Framework EXE, with a zip resource. No installed Python or
// application code executes while files are being replaced. See tools/build_patches.py.
using System;
using System.IO;
using System.IO.Compression;
using System.Collections.Generic;
using System.Diagnostics;
using System.Reflection;
using System.Security;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Patch {
    const string Title = "HPM-OPT Lab 更新";
    const string Product = @"Software\hpmopt\HPM-OPT Lab";
    const string Shell = "hpm-opt-desktop.exe";
    const string Uninstall = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\HPM-OPT Lab";
    static string root, source, target, work, marker;
    static string step = "读取安装信息";
    static bool silent, automatic = false, rolledBack, restoring, replaceUninstaller;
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
        Check(name == Shell || (replaceUninstaller && name == "uninstall.exe") ||
              name.StartsWith("app/", StringComparison.Ordinal) ||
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

    static RegistryKey ReadKey(string name) {
        return Registry.CurrentUser.OpenSubKey(name, RegistryKeyPermissionCheck.ReadSubTree,
                                               RegistryRights.QueryValues);
    }
    static string RegisteredVersion {
        get {
#if PATCH_TEST
            return File.ReadAllText(Path.Combine(root, "mock-registry"));
#else
            return (string)registration.GetValue("DisplayVersion");
#endif
        }
    }
    // A previous update may have finished while Windows denied writing DisplayVersion.
    // The actual base is always checked against VERSION and the payload's file hashes.
    static bool CanUpgradeFrom(string display) {
        Version version;
        return Version.TryParse(display, out version) && version.Build >= 0 &&
               version.Revision == -1 && version <= new Version(source);
    }
    static bool SyncVersion(string value) {
        if (RegisteredVersion == value) return true;
#if PATCH_TEST
        File.WriteAllText(Path.Combine(root, "mock-registry"), value);
        return true;
#else
        step = "同步 Windows 显示版本";
        try {
            using (var key = Registry.CurrentUser.OpenSubKey(Uninstall,
                RegistryKeyPermissionCheck.ReadWriteSubTree, RegistryRights.QueryValues | RegistryRights.SetValue)) {
                Check(key != null && (string)key.GetValue("MainBinaryName") == Shell &&
                      string.Equals(root, ((string)key.GetValue("InstallLocation", "")).Trim('"'),
                                    StringComparison.OrdinalIgnoreCase), "更新期间安装位置发生变化。");
                key.SetValue("DisplayVersion", value, RegistryValueKind.String);
                return (string)key.GetValue("DisplayVersion") == value;
            }
        } catch (UnauthorizedAccessException) { return false; }
          catch (SecurityException) { return false; }
#endif
    }
    static void Locate(string[] args) {
#if PATCH_TEST
        root = Path.GetFullPath(args[0]);
        Check(File.Exists(Path.Combine(root, "mock-registry")), "No test registry");
#else
        registration = ReadKey(Uninstall);
        Check(registration != null && (string)registration.GetValue("MainBinaryName") == Shell,
              "没有找到当前用户安装的 HPM-OPT Lab。");
        root = ((string)registration.GetValue("InstallLocation", "")).Trim('"');
        using (var product = ReadKey(Product)) {
            Check(product != null && Path.IsPathRooted(root) && root.Length > 3 && !root.StartsWith(@"\\") &&
                  string.Equals(root, Path.GetFullPath(root), StringComparison.OrdinalIgnoreCase) &&
                  string.Equals(root, (string)product.GetValue(""), StringComparison.OrdinalIgnoreCase),
                  "安装目录与注册信息不一致。");
        }
#endif
        for (var p = new DirectoryInfo(root); p != null; p = p.Parent) NoLink(p.FullName);
    }
    static void LoadPlan() {
        string plan = Read("manifest");
        string[] rows = plan.Split('\n');
        source = rows[0]; target = rows[1];
        Check(new Version(source) < new Version(target), "补丁版本无效。");
        var workspace = new Version(1, 0, 2);
        replaceUninstaller = source == "0.7.1" ||
            (new Version(source) < workspace && new Version(target) >= workspace);
        marker = Hex(sha.ComputeHash(Encoding.UTF8.GetBytes(plan)));
        work = Path.Combine(root, ".hpm-update-" + source + "-" + target);
        NoLink(work);
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 3; i < rows.Length; i++) {
            string[] cells = rows[i].Split('\t');
            Check(cells.Length == 3 && names.Add(cells[0]), "补丁清单无效。");
            var change = new Change { Path = Managed(cells[0]), Old = cells[1], New = cells[2],
                Id = (i-3).ToString(System.Globalization.CultureInfo.InvariantCulture) };
            if (cells[0] == "uninstall.exe") {
                // Earlier patches retained the uninstaller from the first install.
                // Resolve only an exact match from the signed set. On recovery the
                // original may already be in the transaction's backup directory.
                Check(change.New.Length == 64 && change.Old != "-", "卸载程序清单无效。");
                NoLink(change.Backup);
                string original = File.Exists(change.Backup) ? change.Backup : change.Path;
                if (File.Exists(original)) {
                    string actual = Hex(Hash(original));
                    if (Array.IndexOf(change.Old.Split(','), actual) >= 0) change.Old = actual;
                }
                // An unmatched list can never pass Expect. Never accept an unknown
                // file, even after an interrupted update. A finished update instead
                // checks the one exact New digest via VerifyFiles(true).
            }
            changes.Add(change);
        }
        Check(names.Contains("app/VERSION") && changes.Count > 0 &&
              changes[changes.Count - 1].Path == Managed(Shell), "补丁缺少主程序或版本信息。");
        Check(!replaceUninstaller || names.Contains("uninstall.exe"), "旧版升级包缺少卸载程序。");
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
        string path = Path.Combine(work, name);
        string tmp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        using (var stream = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write)) {
            byte[] bytes = Encoding.ASCII.GetBytes(marker);
            stream.Write(bytes, 0, bytes.Length);
            stream.Flush(true);
        }
#if PATCH_TEST
        if (Environment.GetEnvironmentVariable("PATCH_INTERRUPT_MARKER") == name) Environment.Exit(73);
#endif
        File.Move(tmp, path);
    }
    static bool HasMarker(string name) {
        string path = Path.Combine(work, name);
        NoLink(path);
        return File.Exists(path) && new FileInfo(path).Length == marker.Length && File.ReadAllText(path) == marker;
    }
    static void Rollback() {
        restoring = true;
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
        // Earlier patches wrote the version before the done marker.
        if (RegisteredVersion == target)
            Check(SyncVersion(source), "无法恢复原版本登记，请检查安装权限。");
        File.Delete(Path.Combine(work, "pending"));
        rolledBack = true;
        restoring = false;
    }
    static void Retire(bool owned) {
        // First detach the whole transaction. A locked or unknown file must not leave
        // a half-removed transaction in the active update namespace.
        string retired = Path.Combine(root, ".hpm-recovered-" + source + "-" + target + "-" + Guid.NewGuid().ToString("N"));
        NoLink(work);
        Directory.Move(work, retired);
        if (!owned) return;  // No reliable provenance. Preserve all contents for manual inspection.
        try {
            foreach (var c in changes) {
                foreach (string suffix in new[] { ".new", ".old" }) {
                    string path = Path.Combine(retired, c.Id + suffix);
                    NoLink(path);
                    string expected = suffix == ".old" ? c.Old : c.New;
                    if (File.Exists(path) && expected != "-" && Hex(Hash(path)) == expected)
                        File.Delete(path);
                }
            }
            foreach (string name in new[] { "pending", "done", "owner" }) {
                string path = Path.Combine(retired, name);
                NoLink(path);
                if (File.Exists(path) && new FileInfo(path).Length == marker.Length && File.ReadAllText(path) == marker)
                    File.Delete(path);
            }
            Directory.Delete(retired, false);
        } catch (IOException) {} catch (UnauthorizedAccessException) {} catch (InvalidDataException) {}
    }
    static bool IsComplete(bool updated) {
        try {
            VerifyFiles(updated);
            return File.ReadAllText(Managed("app/VERSION")).Trim() == (updated ? target : source);
        } catch (IOException) { return false; }
          catch (InvalidDataException) { return false; }
    }
    static bool Recover() {
        if (!Directory.Exists(work)) return false;
        bool owner = HasMarker("owner");
        bool done = HasMarker("done");
        bool pending = HasMarker("pending");
        // An interrupted marker write is not evidence of success or failure.
        // Verify every managed file before moving an unrecognised directory.
        if (IsComplete(true)) {
            Retire(owner);
            return true;
        }
        if (!IsComplete(false)) {
            Check(owner && pending && !done,
                  "程序文件不完整且补丁事务无法确认。已保留所有备份，请勿删除更新目录。");
            Rollback();
            VerifyFiles(false);
        }
        if (RegisteredVersion == target)
            Check(SyncVersion(source), "无法恢复原版本登记，请检查安装权限。");
        Retire(owner);
        return false;
    }
    static void VerifyFiles(bool updated) {
        step = "核对 " + (updated ? target : source) + " 程序文件";
        CheckStable();
        foreach (var c in changes) Expect(c.Path, updated ? c.New : c.Old);
    }
    static void Apply() {
        rolledBack = false;
        VerifyFiles(false);
        step = "准备更新文件";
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
            step = "替换并校验程序文件";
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
            WriteMarker("done");
        } catch {
            if (HasMarker("pending")) Rollback();
            VerifyFiles(false);
            Retire(HasMarker("owner"));
            throw;
        }
        try { Retire(HasMarker("owner")); } catch (IOException) {} catch (UnauthorizedAccessException) {}
    }

    [STAThread]
    static int Main(string[] args) {
#if PATCH_TEST
        silent = true;
#else
        automatic = args.Length == 1 && args[0] == "--auto";
        silent = args.Length == 1 && args[0] == "--silent";
        if (args.Length != 0 && !silent && !automatic) return 2;
        Application.EnableVisualStyles();
#endif
        bool owner;
        using (var mutex = new Mutex(true, @"Local\HPM-OPT-Lab-Patch", out owner)) {
            try {
                Check(owner, "已有更新正在运行。");
                Locate(args);
                step = "核对补丁和安装版本";
                bool syncOnly, synced;
                using (var data = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload"))
                using (zip = new ZipArchive(data, ZipArchiveMode.Read)) {
                    LoadPlan();
                    bool recovering = Directory.Exists(work);
                    NoLink(Path.Combine(root, "uninstall.exe"));
                    Check((recovering && replaceUninstaller) || File.Exists(Path.Combine(root, "uninstall.exe")),
                          "缺少卸载程序，请使用完整安装包修复。");
                    string display = RegisteredVersion;
                    Check(CanUpgradeFrom(display) || (recovering && display == target),
                          "此补丁仅适用于 " + source + "，Windows 登记版本为 " + display + "。请在下载页选择对应版本。");
                    WaitForExit();
                    // An interrupted replacement can temporarily leave VERSION absent.
                    string installed = recovering ? null : File.ReadAllText(Managed("app/VERSION")).Trim();
                    syncOnly = installed == target;
                    Check(recovering || syncOnly || installed == source,
                          "此补丁仅适用于 " + source + "，当前为 " + installed + "。请在下载页选择对应版本。");
                    string prompt = syncOnly
                        ? "程序已更新到 " + target + "。是否只重试同步 Windows 显示版本？\n\n安装位置：" + root
                        : "即将从 " + source + " 更新到 " + target +
                          "。\n\n安装位置：" + root + "\n请先备份工作区。更新会保留用户数据。\n\n现在开始更新吗？";
                    if (!silent && !automatic && MessageBox.Show(prompt,
                        Title, MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK) return 2;
                    if (syncOnly || Recover()) {
                        VerifyFiles(true);
                    } else {
                        Check(CanUpgradeFrom(RegisteredVersion) && File.ReadAllText(Managed("app/VERSION")).Trim() == source,
                              "安装版本不匹配，未执行更新。");
                        Apply();
                    }
                    // Only request write access after committing and verifying the program files.
                    synced = SyncVersion(target);
                }
                if (window != null) window.Close();
                if (!synced) {
                    string warning = "程序文件已校验，当前版本为 " + target +
                        "。Windows 未能同步显示版本，系统应用列表可能仍显示旧版本。\n可再次运行此补丁单独同步显示版本。";
                    if (silent) Console.Error.WriteLine(warning);
                    else MessageBox.Show(warning, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                } else if (syncOnly && !silent) {
                    MessageBox.Show("Windows 显示版本已同步至 " + target + "。", Title);
                }
                if (!silent && !syncOnly) {
                    try {
                        Process.Start(new ProcessStartInfo(Managed(Shell)) { WorkingDirectory = root, UseShellExecute = false });
                    } catch (Exception e) {
                        MessageBox.Show("已更新到 " + target + "，请手动启动软件。\n" + e.Message, Title);
                    }
                }
                return synced ? 0 : 3;
            } catch (Exception ex) {
                string error = step + "失败\n" + ex.Message;
                if (restoring) {
                    error += "\n\n恢复未完成。请保留更新备份，彻底退出软件后再次运行同一补丁以恢复原版本。";
                } else if (work != null && Directory.Exists(work)) {
                    error += "\n\n更新目录已保留。请关闭占用程序后重试同一补丁。若程序不完整且备份来源不明，请先保留目录并联系维护者。";
                } else if (rolledBack) {
                    error += "\n\n已回滚到原版本。可改用完整安装包覆盖原安装目录，无需卸载。";
                } else {
                    error += "\n\n请从托盘彻底退出软件后重试，或从 https://zttt-lab.com/ 下载完整安装包覆盖安装。";
                }
                if (silent) Console.Error.WriteLine(error);
                else if (rolledBack && !restoring) {
                    if (MessageBox.Show(error + "\n是否打开官方下载页？", Title, MessageBoxButtons.YesNo,
                            MessageBoxIcon.Warning) == DialogResult.Yes) {
                        try { Process.Start("https://zttt-lab.com/"); }
                        catch (Exception) { MessageBox.Show("请在浏览器中打开 https://zttt-lab.com/", Title); }
                    }
                } else MessageBox.Show(error, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            } finally {
                if (registration != null) registration.Dispose();
            }
        }
    }
}
