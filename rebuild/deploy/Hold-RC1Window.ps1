[CmdletBinding(DefaultParameterSetName = 'Hold')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Inspect')]
    [datetimeoffset] $InspectAt
)
$ErrorActionPreference = 'Stop'

if (-not ('RC1.IdleWindow' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Threading;

namespace RC1 {
    public static class IdleWindow {
        [DllImport("kernel32.dll")]
        private static extern uint SetThreadExecutionState(uint flags);

        private static readonly TimeSpan Start = TimeSpan.Parse("16:10:00", System.Globalization.CultureInfo.InvariantCulture);
        private static readonly TimeSpan End = TimeSpan.Parse("05:15:00", System.Globalization.CultureInfo.InvariantCulture);

        public static int Seconds(DateTimeOffset clock) {
            var now = clock.UtcDateTime;
            var day = now.TimeOfDay < End ? now.Date.AddDays(-1) : now.Date;
            if (day.DayOfWeek == DayOfWeek.Saturday || day.DayOfWeek == DayOfWeek.Sunday ||
                now < day + Start) return 0;
            return (int)Math.Ceiling((day.AddDays(1) + End - now).TotalSeconds);
        }

        public static void Hold() {
            var start = DateTimeOffset.UtcNow;
            int seconds = Seconds(start);
            if (seconds == 0) return;
            if (SetThreadExecutionState(0x80000001) == 0)
                throw new InvalidOperationException("RC1 could not request system availability.");
            try {
                var limit = System.Diagnostics.Stopwatch.StartNew();
                while (limit.Elapsed.TotalSeconds < seconds) {
                    var clock = DateTimeOffset.UtcNow;
                    if (clock < start || clock >= start.AddSeconds(seconds) || Seconds(clock) == 0) break;
                    Thread.Sleep(1000);
                }
            } finally {
                if (SetThreadExecutionState(0x80000000) == 0)
                    throw new InvalidOperationException("RC1 could not release system availability.");
            }
        }
    }
}
'@
}
if ($PSCmdlet.ParameterSetName -eq 'Inspect') {
    return [RC1.IdleWindow]::Seconds($InspectAt)
}
[RC1.IdleWindow]::Hold()
