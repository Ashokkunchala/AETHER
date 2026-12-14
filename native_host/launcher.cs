// AETHER native messaging launcher.
//
// Chrome's native messaging host manifest requires an executable path and
// cannot pass arguments, so this tiny launcher reads sibling `launcher.cfg`
// (line 1 = python executable, line 2 = host script) and proxies stdio to the
// Python host process. Compile-time: .NET Framework csc (in-box on Windows).
//
// cfg parsing avoids any JSON dependency; both lines are written by
// native_host/install_native_host.ps1.
using System;
using System.Diagnostics;
using System.IO;
using System.Threading;

namespace AetherNativeHost
{
    internal static class Launcher
    {
        private static int Main(string[] args)
        {
            string dir = Path.GetDirectoryName(
                System.Reflection.Assembly.GetExecutingAssembly().Location);
            string cfgPath = Path.Combine(dir, "launcher.cfg");
            if (!File.Exists(cfgPath))
            {
                Console.Error.WriteLine("AETHER: launcher.cfg not found at " + cfgPath);
                return 3;
            }

            string[] lines;
            try
            {
                lines = File.ReadAllLines(cfgPath);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("AETHER: cannot read launcher.cfg: " + ex.Message);
                return 3;
            }

            if (lines.Length < 2)
            {
                Console.Error.WriteLine("AETHER: launcher.cfg must contain python and script paths");
                return 3;
            }

            string python = lines[0].Trim();
            string script = lines[1].Trim();
            if (python.Length == 0 || script.Length == 0)
            {
                Console.Error.WriteLine("AETHER: launcher.cfg paths must not be empty");
                return 3;
            }
            if (!File.Exists(python))
            {
                Console.Error.WriteLine("AETHER: python executable not found: " + python);
                return 4;
            }
            if (!File.Exists(script))
            {
                Console.Error.WriteLine("AETHER: host script not found: " + script);
                return 4;
            }

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = python;
            psi.Arguments = "\"" + script + "\"";
            psi.UseShellExecute = false;
            psi.RedirectStandardInput = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.CreateNoWindow = true;
            psi.WorkingDirectory = Path.GetDirectoryName(script);

            Process child;
            try
            {
                child = Process.Start(psi);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("AETHER: failed to start host: " + ex.Message);
                return 5;
            }
            if (child == null)
            {
                Console.Error.WriteLine("AETHER: Process.Start returned no process");
                return 5;
            }

            Stream chromeIn = Console.OpenStandardInput();
            Stream chromeOut = Console.OpenStandardOutput();
            Stream chromeErr = Console.OpenStandardError();

            Thread outThread = new Thread(() => CopyStream(child.StandardOutput.BaseStream, chromeOut));
            Thread errThread = new Thread(() => CopyStream(child.StandardError.BaseStream, chromeErr));
            Thread inThread = new Thread(() =>
            {
                CopyStream(chromeIn, child.StandardInput.BaseStream);
                // Chrome closed our stdin: propagate EOF so the host exits.
                try { child.StandardInput.BaseStream.Close(); }
                catch (Exception) { }
            });

            outThread.IsBackground = true;
            errThread.IsBackground = true;
            inThread.IsBackground = true;
            outThread.Start();
            errThread.Start();
            inThread.Start();

            child.WaitForExit();
            outThread.Join(2000);
            errThread.Join(2000);
            inThread.Join(2000);
            return child.ExitCode;
        }

        private static void CopyStream(Stream from, Stream to)
        {
            byte[] buffer = new byte[8192];
            try
            {
                int read;
                while ((read = from.Read(buffer, 0, buffer.Length)) > 0)
                {
                    to.Write(buffer, 0, read);
                    to.Flush();
                }
            }
            catch (IOException) { }
            catch (ObjectDisposedException) { }
            catch (InvalidOperationException) { }
            try { to.Flush(); }
            catch (Exception) { }
        }
    }
}
