using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;

internal static class Launcher
{
    private static readonly string RunId = Guid.NewGuid().ToString("N").Substring(0, 12);
    private static readonly int LauncherId = Process.GetCurrentProcess().Id;
    private static string logFile;
    private static bool tempLog;
    private static bool test;

    private static void Log(string message)
    {
        try
        {
            using (var stream = new FileStream(logFile, FileMode.Append, FileAccess.Write,
                                               FileShare.ReadWrite | FileShare.Delete))
            using (var writer = new StreamWriter(stream, new System.Text.UTF8Encoding(false)))
                writer.WriteLine("{0:yyyy-MM-dd HH:mm:ss,fff} run={1} pid={2} launcher {3}",
                                 DateTime.Now, RunId, LauncherId, message);
        }
        catch (Exception) { } // Never block a launch if the log is unavailable.
    }

    private static void OpenLog()
    {
        foreach (bool temporary in new[] { false, true })
        {
            try
            {
                string baseDir = temporary ? Path.GetTempPath()
                    : Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                if (String.IsNullOrEmpty(baseDir))
                    continue;
                string dir = Path.Combine(baseDir, "ОСЭК-Remastered");
                Directory.CreateDirectory(dir);
                string file = Path.Combine(dir, "OSEK-Diagnostics.log");
                // Limit growth even if the Python child cannot start at all.
                if (File.Exists(file) && new FileInfo(file).Length >= 2000000)
                {
                    if (File.Exists(file + ".1"))
                    {
                        File.Delete(file + ".2");
                        File.Move(file + ".1", file + ".2");
                    }
                    File.Move(file, file + ".1");
                }
                using (File.Open(file, FileMode.Append, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete)) { }
                logFile = file;
                tempLog = temporary;
                return;
            }
            catch (Exception) { }
        }
    }

    private static void LogError(string stage, Exception error)
    {
        Log(stage + " error=" + error.GetType().Name + " hresult=0x"
            + Marshal.GetHRForException(error).ToString("X8"));
    }

    private static void ShowError(string reason)
    {
        if (!test)
        {
            string note = logFile == null ? "" : "\n\nЖурнал для диагностики\n" + logFile;
            MessageBoxW(IntPtr.Zero, reason + note, "ОСЭК-Remastered", 0x10);
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        test = args.Length == 1 && args[0] == "--packaging-check";
        OpenLog();
        try
        {
            Log("start os=" + Environment.OSVersion.Version + " clr=" + Environment.Version
                + " bits=" + (IntPtr.Size * 8) + " self_test=" + test);
            return Run();
        }
        catch (Exception error)
        {
            LogError("launcher_failed", error);
            ShowError("Не удалось запустить ОСЭК. Проверьте, что архив полностью распакован.");
            return 1;
        }
    }

    private static int Run()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string executable = Process.GetCurrentProcess().MainModule.FileName;
        string internalDir = Path.Combine(root, "_internal");
        string runtime = Path.Combine(internalDir, "webview2");
        string childPath = Path.Combine(internalDir, "OSEK-App.exe");
        bool webview = File.Exists(Path.Combine(runtime, "msedgewebview2.exe"));
        bool childExists = File.Exists(childPath);
        bool library = File.Exists(Path.Combine(internalDir, "library.zip"));
        Log("bundle webview2=" + webview + " child=" + childExists + " library=" + library
            + " path_length=" + internalDir.Length);
        if (!childExists || !library || !webview)
        {
            Log("bundle_incomplete");
            ShowError("В папке ОСЭК не хватает файлов. Распакуйте весь архив в новую локальную папку.");
            return 1;
        }
        Log("webview2_permissions_start");
        if (!PrepareRuntime(runtime))
        {
            ShowError("Не удалось открыть встроенный WebView2. Распакуйте весь архив ОСЭК в локальную папку с доступом на запись.");
            return 1;
        }
        if (!test)
            UpdateShortcut(executable, root);

        var start = new ProcessStartInfo(childPath);
        start.WorkingDirectory = internalDir;
        start.UseShellExecute = false;
        if (test)
            start.Arguments = "--packaging-check";
        start.EnvironmentVariables["WEBVIEW2_BROWSER_EXECUTABLE_FOLDER"] = runtime;
        start.EnvironmentVariables["OSEK_LAUNCHER_PID"] = LauncherId.ToString();
        start.EnvironmentVariables["OSEK_RUN_ID"] = RunId;
        start.EnvironmentVariables["OSEK_LOG_TEMP"] = tempLog ? "1" : "0";
        Log("child_start");
        using (var child = Process.Start(start))
        {
            Log("child_started pid=" + child.Id);
            child.WaitForExit();
            int exit = child.ExitCode;
            Log("child_exit code=" + exit + " hex=0x" + exit.ToString("X8"));
            // Exit 10 means the child already displayed the stage-specific dialog.
            if (exit != 0 && exit != 10)
                ShowError("ОСЭК завершилась с ошибкой. Код 0x" + exit.ToString("X8") + ".");
            return exit;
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
            Log("webview2_permissions_ok changed=" + changed);
            return true;
        }
        catch (Exception error)
        {
            LogError("webview2_permissions_failed", error);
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
        catch (Exception error)
        {
            LogError("shortcut_failed", error);
        }
    }
}
