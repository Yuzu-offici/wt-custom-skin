using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;

// Minimal Apache-2.0 native Windows launcher for Arachne AEP 1 desktop runtime.
// Resolves local Python (preferring Blender Python from wt-custom-skin config)
// and forwards JSON-RPC 2.0 stdin/stdout cleanly to sibling wt_arachne_bridge.py.
static class Program
{
    static string ReadJsonString(string path, string key)
    {
        if (!File.Exists(path)) return null;
        try
        {
            string txt = File.ReadAllText(path, Encoding.UTF8);
            var m = Regex.Match(txt, "\"" + Regex.Escape(key) + "\"\\s*:\\s*\"((?:\\\\.|[^\"\\\\])*)\"");
            if (m.Success) return Regex.Unescape(m.Groups[1].Value);
        }
        catch { }
        return null;
    }

    static string FindBlenderPython(string blenderExe)
    {
        if (string.IsNullOrEmpty(blenderExe) || !File.Exists(blenderExe)) return null;
        string bdir = Path.GetDirectoryName(blenderExe);
        try
        {
            foreach (string sub in Directory.GetDirectories(bdir))
            {
                string cand = Path.Combine(sub, "python", "bin", "python.exe");
                if (File.Exists(cand)) return cand;
            }
        }
        catch { }
        return null;
    }

    static string ResolvePython(string userHome)
    {
        var cfgPaths = new[]
        {
            Path.Combine(userHome, ".gemini", "config", "plugins", "wt-custom-skin", "config.json"),
            Path.Combine(userHome, ".gemini", "config", "wt-custom-skin.json")
        };

        foreach (string cfg in cfgPaths)
        {
            string py = ReadJsonString(cfg, "blender_python");
            if (!string.IsNullOrEmpty(py) && File.Exists(py)) return py;
            string bexe = ReadJsonString(cfg, "blender_exe");
            string bpy = FindBlenderPython(bexe);
            if (!string.IsNullOrEmpty(bpy)) return bpy;
        }

        // Fallback: search PATH for python.exe
        string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string dir in pathEnv.Split(';'))
        {
            if (string.IsNullOrWhiteSpace(dir)) continue;
            try
            {
                string cand = Path.Combine(dir.Trim(), "python.exe");
                if (File.Exists(cand)) return cand;
            }
            catch { }
        }
        return null;
    }

    static int Main(string[] args)
    {
        string exeDir = AppDomain.CurrentDomain.BaseDirectory;
        string bridgePy = Path.Combine(exeDir, "wt_arachne_bridge.py");
        string userHome = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string appData = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);

        string pyExe = ResolvePython(userHome);
        if (string.IsNullOrEmpty(pyExe) || !File.Exists(pyExe))
        {
            Console.Write("{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32000,\"message\":\"Python runtime not found. Configure blender_exe or blender_python in ~/.gemini/config/wt-custom-skin.json.\"}}");
            return 0;
        }

        var psi = new ProcessStartInfo
        {
            FileName = pyExe,
            Arguments = "-B -X utf8 \"" + bridgePy + "\"",
            WorkingDirectory = exeDir,
            UseShellExecute = false,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };

        // Restore standard Windows user profile env vars stripped by AEP sandbox
        if (!string.IsNullOrEmpty(userHome)) psi.EnvironmentVariables["USERPROFILE"] = userHome;
        if (!string.IsNullOrEmpty(localApp)) psi.EnvironmentVariables["LOCALAPPDATA"] = localApp;
        if (!string.IsNullOrEmpty(appData)) psi.EnvironmentVariables["APPDATA"] = appData;

        using (var proc = Process.Start(psi))
        {
            using (var inStream = Console.OpenStandardInput())
            using (var childIn = proc.StandardInput.BaseStream)
            {
                inStream.CopyTo(childIn);
            }
            using (var outMs = new MemoryStream())
            {
                proc.StandardOutput.BaseStream.CopyTo(outMs);
                string stderr = proc.StandardError.ReadToEnd();
                proc.WaitForExit();
                if (!string.IsNullOrEmpty(stderr)) Console.Error.Write(stderr);
                using (var hostOut = Console.OpenStandardOutput())
                {
                    outMs.WriteTo(hostOut);
                    hostOut.Flush();
                }
                return proc.ExitCode;
            }
        }
    }
}
