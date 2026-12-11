using System;
using System.IO;

namespace GRAL_2001
{
    internal static class GffCache
    {
        internal static string FieldPath(int field) =>
            Path.Combine(Program.GFFFilePath, field.ToString("00000") + ".gff");

        internal static void Publish(string temporary, string target)
        {
            // On Windows MoveFileEx can reject an open destination even with FileShare.Delete.
            // ReplaceFile keeps existing readers on the old file while new readers see the new one.
            if (OperatingSystem.IsWindows() && File.Exists(target))
                File.Replace(temporary, target, null);
            else
                File.Move(temporary, target, overwrite: true);
        }

        // Keep the sidecar in place. Unlinking it can let two Unix writers lock different inodes.
        internal static IDisposable Acquire(int field)
        {
            if (!File.Exists("GRAL_FlowFields.txt"))
                return null;

            string path = FieldPath(field) + ".lock";
            var token = Program.CancelToken.Token;
            while (true)
            {
                token.ThrowIfCancellationRequested();
                try
                {
                    return new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
                }
                catch (IOException ex) when ((ex.HResult & 0xffff) is 32 or 11 or 35)
                {
                    token.WaitHandle.WaitOne(100);
                }
            }
        }
    }
}
