// Run the production patch entry point in this process only. RegOverridePredefKey
// does not propagate to a child process. The Python parent removes the volatile
// fixture even if this process times out or the patch exits abruptly.
using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using Microsoft.Win32;

internal static class IsolatedRegistryPatchHost {
    const string Uninstall = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\HPM-OPT Lab";
    const string Product = @"Software\hpmopt\HPM-OPT Lab";
    static readonly IntPtr CurrentUser = new IntPtr(unchecked((int)0x80000001));
    [DllImport("advapi32.dll")]
    static extern int RegOverridePredefKey(IntPtr key, IntPtr replacement);

    static void Require(bool ok, string error) {
        if (!ok) throw new InvalidOperationException(error);
    }

    static RegistryKey Temporary(RegistryKey parent, string name) {
        return parent.CreateSubKey(name, RegistryKeyPermissionCheck.ReadWriteSubTree, RegistryOptions.Volatile);
    }

    static void Restrict(RegistryKey sandbox, string access) {
        if (access == "allow") return;
        Require(access == "limited" || access == "deny", "Invalid test case");
        // "limited" permits SetValue but denies the broader rights requested by OpenSubKey(name, true).
        var denied = access == "deny" ? RegistryRights.SetValue : RegistryRights.CreateSubKey;
        using (var key = sandbox.OpenSubKey(Uninstall, RegistryKeyPermissionCheck.ReadWriteSubTree,
                                           RegistryRights.ReadPermissions | RegistryRights.ChangePermissions))
        using (var identity = WindowsIdentity.GetCurrent()) {
            var acl = key.GetAccessControl();
            acl.AddAccessRule(new RegistryAccessRule(identity.User, denied, AccessControlType.Deny));
            key.SetAccessControl(acl);
        }
        try {
            using (var key = sandbox.OpenSubKey(Uninstall, true)) { }
        } catch (SecurityException) { return; }
          catch (UnauthorizedAccessException) { return; }
        throw new InvalidOperationException("Expected the original write request to be denied");
    }

    static void Probe(string token, string root, string expected) {
        // Stop before looking up installation details if the mapping is not in effect.
        Require((string)Registry.CurrentUser.GetValue("isolation") == token, "Missing HKCU override");
        using (var info = Registry.CurrentUser.OpenSubKey(Uninstall))
        using (var product = Registry.CurrentUser.OpenSubKey(Product)) {
            Require((string)info.GetValue("InstallLocation") == "\"" + root + "\"" &&
                    (string)product.GetValue("") == root, "Unexpected test installation");
            Require((string)info.GetValue("DisplayVersion") == expected, "Unexpected DisplayVersion");
        }
    }

    [STAThread]
    static int Main(string[] args) {
        try {
            string root = Path.GetFullPath(args[0]), token = Guid.ParseExact(args[1], "N").ToString("N");
            string scratch = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            Require(String.Equals(Path.GetDirectoryName(scratch), Path.GetTempPath().TrimEnd('\\'),
                                  StringComparison.OrdinalIgnoreCase) &&
                    root.StartsWith(scratch + "\\", StringComparison.OrdinalIgnoreCase), "Not in test directory");
            for (var p = new DirectoryInfo(root); p != null; p = p.Parent)
                Require((p.Attributes & FileAttributes.ReparsePoint) == 0, "Unexpected link");
            Require(File.ReadAllText(Path.Combine(root, "uninstall.exe")) == "old uninstaller", "Missing test marker");
            var bytes = File.ReadAllBytes(Path.Combine(scratch, "release-patch.exe"));
            using (var sha = SHA256.Create())
                Require(BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant() == args[2],
                        "Unexpected patch bytes");
            string name = "HPMOptPatchTest-" + token;
            Require(Registry.CurrentUser.OpenSubKey(name) == null, "Test key already exists");
            using (var sandbox = Temporary(Registry.CurrentUser, name)) {
                sandbox.SetValue("isolation", token);
                using (var info = Temporary(sandbox, Uninstall)) {
                    info.SetValue("InstallLocation", "\"" + root + "\"");
                    info.SetValue("MainBinaryName", "hpm-opt-desktop.exe");
                    info.SetValue("DisplayVersion", args[4]);
                }
                using (var product = Temporary(sandbox, Product)) product.SetValue("", root);
                Restrict(sandbox, args[3]);
                Require(RegOverridePredefKey(CurrentUser, sandbox.Handle.DangerousGetHandle()) == 0, "Override failed");
                try {
                    Probe(token, root, args[4]);
                    var patch = Assembly.Load(bytes);
                    Require(patch.EntryPoint.DeclaringType.FullName == "Patch" &&
                            patch.GetManifestResourceInfo("payload") != null, "Invalid patch entry point");
                    int result = (int)patch.EntryPoint.Invoke(null, new object[] { new[] { "--silent" } });
                    Probe(token, root, args[5]);
                    return result;
                } finally {
                    Require(RegOverridePredefKey(CurrentUser, IntPtr.Zero) == 0, "Reset failed");
                }
            }
        } catch (Exception error) {
            Console.Error.WriteLine(error);
            return 100; // Distinguish test harness failures from patch exit codes.
        }
    }
}
