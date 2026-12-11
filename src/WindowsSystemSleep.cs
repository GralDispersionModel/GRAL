using System;
using System.Runtime.InteropServices;

namespace GRAL_2001
{
    internal static class WindowsSystemSleep
    {
        private const uint ES_CONTINUOUS = 0x80000000;
        private const uint ES_SYSTEM_REQUIRED = 0x00000001;

        // Windows requires the same thread to set and restore its execution state.
        [ThreadStatic]
        private static uint previousThreadState;

        [DllImport("kernel32.dll", ExactSpelling = true)]
        private static extern uint SetThreadExecutionState(uint flags);

        internal static void PreventIdleSleep()
        {
            if (!OperatingSystem.IsWindows()) return;

            previousThreadState = SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
            if (previousThreadState == 0)
            {
                Console.Error.WriteLine("Warning: GRAL could not prevent Windows automatic sleep.");
            }
        }

        internal static void Restore()
        {
            if (previousThreadState == 0) return;

            if (SetThreadExecutionState(ES_CONTINUOUS | previousThreadState) == 0)
            {
                Console.Error.WriteLine("Warning: GRAL could not restore the Windows thread execution state.");
            }
            previousThreadState = 0;
        }
    }
}
