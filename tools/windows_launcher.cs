using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;

internal static class Launcher
{
    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string executable = Process.GetCurrentProcess().MainModule.FileName;
        bool test = args.Length == 1 && args[0] == "--packaging-check";
        string internalDir = Path.Combine(root, "_internal");
        string runtime = Path.Combine(internalDir, "webview2");
        if (!File.Exists(Path.Combine(runtime, "msedgewebview2.exe")) || !PrepareRuntime(runtime))
        {
            if (!test)
                MessageBoxW(IntPtr.Zero, "Не удалось открыть встроенный WebView2. Распакуйте весь архив ОСЭК в локальную папку с доступом на запись.", "ОСЭК-Remastered", 0x10);
            return 1;
        }
        if (!test)
            UpdateShortcut(executable, root);

        var start = new ProcessStartInfo(Path.Combine(internalDir, "OSEK-App.exe"));
        start.WorkingDirectory = internalDir;
        start.UseShellExecute = false;
        if (test)
            start.Arguments = "--packaging-check";
        start.EnvironmentVariables["WEBVIEW2_BROWSER_EXECUTABLE_FOLDER"] = runtime;
        start.EnvironmentVariables["OSEK_LAUNCHER_PID"] = Process.GetCurrentProcess().Id.ToString();
        using (var child = Process.Start(start))
        {
            child.WaitForExit();
            return child.ExitCode;
        }
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBoxW(IntPtr window, string text, string title, uint flags);

    private static bool PrepareRuntime(string runtime)
    {
        try
        {
            DirectorySecurity permissions = Directory.GetAccessControl(runtime, AccessControlSections.Access);
            const FileSystemRights rights = FileSystemRights.ReadAndExecute;
            const InheritanceFlags inheritance = InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit;
            bool changed = false;
            foreach (string value in new[] { "S-1-15-2-1", "S-1-15-2-2" })
            {
                var sid = new SecurityIdentifier(value);
                bool present = false;
                foreach (FileSystemAccessRule rule in permissions.GetAccessRules(true, true, typeof(SecurityIdentifier)))
                {
                    if (rule.IdentityReference.Equals(sid) && rule.AccessControlType == AccessControlType.Allow
                        && (rule.FileSystemRights & rights) == rights && (rule.InheritanceFlags & inheritance) == inheritance
                        && rule.PropagationFlags == PropagationFlags.None)
                        present = true;
                }
                if (present)
                    continue;
                permissions.AddAccessRule(new FileSystemAccessRule(sid, rights, inheritance,
                    PropagationFlags.None, AccessControlType.Allow));
                changed = true;
            }
            if (changed)
                Directory.SetAccessControl(runtime, permissions);
            return true;
        }
        catch (UnauthorizedAccessException)
        {
            return false;
        }
        catch (IOException)
        {
            return false;
        }
    }

    private static void UpdateShortcut(string executable, string root)
    {
        try
        {
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            if (String.IsNullOrEmpty(programs))
                return;
            Directory.CreateDirectory(programs);
            string path = Path.Combine(programs, "OSEK Launcher.lnk");
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            dynamic shortcut = shell.CreateShortcut(path);
            if (!String.Equals((string)shortcut.TargetPath, executable, StringComparison.OrdinalIgnoreCase)
                || !String.Equals((string)shortcut.WorkingDirectory, root, StringComparison.OrdinalIgnoreCase))
            {
                shortcut.TargetPath = executable;
                shortcut.WorkingDirectory = root;
                shortcut.IconLocation = executable + ",0";
                shortcut.Save();
            }
            Marshal.FinalReleaseComObject(shortcut);
            Marshal.FinalReleaseComObject(shell);
        }
        catch (Exception)
        {
            // Start menu redirection or local policy must not prevent startup.
        }
    }
}
