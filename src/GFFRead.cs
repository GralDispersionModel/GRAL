#region Copyright
///<remarks>
/// <Graz Lagrangian Particle Dispersion Model>
/// Copyright (C) [2019]  [Dietmar Oettl, Markus Kuntner]
/// This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by
/// the Free Software Foundation version 3 of the License
/// This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of
/// MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU General Public License for more details.
/// You should have received a copy of the GNU General Public License along with this program.  If not, see <https://www.gnu.org/licenses/>.
///</remarks>
#endregion

using System;
using System.IO;
using System.IO.Compression;
using System.Threading.Tasks;


namespace GRAL_2001
{
    class ReadGralFlowFields
    {
        private const int ZIP_LEAD_BYTES = 0x04034b50;

        /// <summary>
        ///Read a GRAL flow field file
        /// </summary>
        public static bool Read(int WeatherSituation, bool firstLoop)
        {
            string path = GffCache.FieldPath(WeatherSituation);
            if (!File.Exists(path)) return false;
            bool applying = false;
            try
            {
                // Keep one handle while a peer can replace the path.
                using var file = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
                using var reader = new BinaryReader(file);
                bool zipped = reader.ReadInt32() == ZIP_LEAD_BYTES;
                file.Position = 0;
                if (zipped)
                {
                    using var archive = new ZipArchive(file, ZipArchiveMode.Read);
                    var entry = archive.Entries[0];
                    // A damaged member can advertise its original size and fail near the end of inflation.
                    // Check it before overwriting wind components used by the computed fallback.
                    using (var probe = entry.Open())
                    {
                        byte[] buffer = new byte[32768];
                        for (long remaining = entry.Length; remaining > 0; remaining -= buffer.Length)
                            probe.ReadExactly(buffer.AsSpan(0, (int)Math.Min(remaining, buffer.Length)));
                        if (probe.ReadByte() != -1) throw new InvalidDataException("Invalid GFF member length");
                    }
                    using var contents = new BinaryReader(entry.Open());
                    ReadGffData(contents, path, entry.Length, firstLoop, ref applying);
                }
                else
                    ReadGffData(reader, path, file.Length, firstLoop, ref applying);
                return true;
            }
            catch (Exception ex) when (!applying)
            {
                Console.WriteLine("Error when reading file " + path + ": " + ex.Message);
                return false;
            }
        }

        // Validate the geometry and the field's terrain indices together, before installing either grid.
        private static void PrepareGeometry(BinaryReader wind, int format, long length, bool firstLoop, ref bool applying)
        {
            const int headerBytes = 32;
            long required = headerBytes + 6L * (Program.NII + 1) * (Program.NJJ + 1) * (Program.NKK + 1);
            if (format == -3) required = headerBytes + 2L * Program.NII * Program.NJJ;
            else if (length < required) throw new EndOfStreamException("Incomplete wind field");

            using var read2 = Program.GeometryAlreadyRead ? null : new BinaryReader(
                File.Open("GRAL_geometries.txt", FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete));
            long cellsStart = 0;
            float minimumHeight = 0;
            if (read2 != null)
            {
                int dummy = read2.ReadInt32();
                if (dummy != Program.NKK)
                {
                    throw new IOException("Error when reading file GRAL_geometries.txt: field dimension in z-direction do not match");
                }
                dummy = read2.ReadInt32();
                if (dummy != Program.NJJ)
                {
                    throw new IOException("Error when reading file GRAL_geometries.txt: field dimension in y-direction do not match");
                }
                dummy = read2.ReadInt32();
                if (dummy != Program.NII)
                {
                    throw new IOException("Error when reading file GRAL_geometries.txt: field dimension in x-direction do not match");
                }
                dummy = read2.ReadInt32();
                if (dummy != Program.IKOOAGRAL)
                {
                    throw new IOException("Error when reading file GRAL_geometries.txt: western border do not match");
                }
                dummy = read2.ReadInt32();
                if (dummy != Program.JKOOAGRAL)
                {
                    throw new IOException("Error when reading file GRAL_geometries.txt: southern borders do not match");
                }

                float dzk1 = read2.ReadSingle();
                if (!float.IsFinite(dzk1) || Math.Abs(dzk1 - Program.DZK[1]) > 0.001)
                {
                    throw new IOException("Vertical cell height does not match");
                }
                float stretch = read2.ReadSingle();

                // Check if *.gff file matches the recent GRAL.geb settings for the vertical grid
                if (!float.IsFinite(stretch) || Math.Abs(stretch - Program.StretchFF) > 0.001)
                {
                    throw new IOException("Stretching factor");
                }
                if (stretch < 0.1)
                {
                    int sliceCount = read2.ReadInt32();
                    if (sliceCount != Program.StretchFlexible.Count)
                    {
                        throw new IOException("Slice count does not match");
                    }

                    for (int i = 0; i < sliceCount; i++)
                    {
                        if (!(Math.Abs(read2.ReadSingle() - Program.StretchFlexible[i][0]) <= 0.001))
                        {
                            throw new IOException("Stretch height does not match at number " + (i + 2).ToString());
                        }
                        if (!(Math.Abs(read2.ReadSingle() - Program.StretchFlexible[i][1]) <= 0.001))
                        {
                            throw new IOException("Stretch factor  does not match at number " + (i + 2).ToString());
                        }
                    }
                }

                minimumHeight = read2.ReadSingle();
                if (!float.IsFinite(minimumHeight)) throw new InvalidDataException("Invalid minimum terrain height");
                cellsStart = read2.BaseStream.Position;
            }
            if (read2 != null || format == -3)
            {
                for (int i = 1; i <= Program.NII + 1; i++)
                {
                    for (int j = 1; j <= Program.NJJ + 1; j++)
                    {
                        int level = Program.KKART[i][j];
                        if (read2 != null)
                        {
                            float surface = read2.ReadSingle();
                            level = read2.ReadInt32();
                            float height = read2.ReadSingle();
                            if (!float.IsFinite(surface) || level < 0 || level > Program.NKK + 1 || !float.IsFinite(height))
                                throw new InvalidDataException("Invalid GRAL geometry cell");
                        }
                        if (format == -3)
                        {
                            if (i <= Program.NII && j <= Program.NJJ && wind.ReadInt16() != level)
                                throw new InvalidDataException("Building or terrain of flow field does not match");
                            required += 6L * (Program.NKK + 2 - Math.Max(1, level));
                        }
                    }
                }
                if (length < required) throw new EndOfStreamException("Incomplete wind field");
            }

            // All format checks passed. An I/O failure on the verified handles now stops the run.
            applying = true;
            if (read2 != null)
            {
                read2.BaseStream.Position = cellsStart;
                Program.AHMIN = minimumHeight;
                for (int i = 1; i <= Program.NII + 1; i++)
                {
                    for (int j = 1; j <= Program.NJJ + 1; j++)
                    {
                        Program.AHK[i][j] = read2.ReadSingle();
                        Program.KKART[i][j] = (short)read2.ReadInt32();
                        float height = read2.ReadSingle();
                        if (firstLoop) Program.BUI_HEIGHT[i][j] = height;
                    }
                }
                Program.GeometryAlreadyRead = true;
            }
        }

        private static void ReadGffData(BinaryReader reader, string GRALflowfield, long length, bool firstLoop, ref bool applying)
        {
            Int32 dummy = Math.Abs(reader.ReadInt32()); // negative values at strong compressed files
            if (dummy != Program.NKK)
            {
                throw new IOException("Error when reading file " + GRALflowfield + ": field dimension in z-direction does not match");
            }
            dummy = reader.ReadInt32();
            if (dummy != Program.NJJ)
            {
                throw new IOException("Error when reading file " + GRALflowfield + ": field dimension in y-direction does not match");
            }
            dummy = reader.ReadInt32();
            if (dummy != Program.NII)
            {
                throw new IOException("Error when reading file " + GRALflowfield + ": field dimension in x-direction does not match");
            }

            Single direction = reader.ReadSingle();
            Single speed = reader.ReadSingle();
            int ak = reader.ReadInt32();
            Single GRAL_cellsize_ff = reader.ReadSingle();
            if (GRAL_cellsize_ff != Program.DXK)
            {
                throw new IOException("Error when reading file " + GRALflowfield + ": horizontal grid size does not match");
            }
            int header = reader.ReadInt32();

            if (header is not (-1 or -2 or -3))
                throw new InvalidDataException("Unknown flow field format in " + GRALflowfield);
            PrepareGeometry(reader, header, length, firstLoop, ref applying);

            if (header == -1)
            {
                byte[] readData;
                for (int i = 1; i <= Program.NII + 1; i++)
                {
                    for (int j = 1; j <= Program.NJJ + 1; j++)
                    {
                        readData = reader.ReadBytes((Program.NKK + 1) * 6); // read all vertical bytes of one point
                        int index = 0;

                        for (int k = 1; k <= Program.NKK + 1; k++)
                        {
                            Program.UK[i][j][k - 1] = (float)(BitConverter.ToInt16(readData, index) * 0.01F); // 2 Bytes  = word integer value
                            index += 2;
                            Program.VK[i][j][k - 1] = (float)(BitConverter.ToInt16(readData, index) * 0.01F);
                            index += 2;
                            Program.WK[i][j][k] = (float)(BitConverter.ToInt16(readData, index) * 0.01F);
                            index += 2;
                        }
                    }
                }
            }
            else if (header == -2) // new format - better compression factor!
            {
                byte[] readData;
                for (int k = 1; k <= Program.NKK + 1; k++)
                {
                    for (int i = 1; i <= Program.NII + 1; i++)
                    {
                        float[][] UK_L = Program.UK[i];
                        float[][] VK_L = Program.VK[i];
                        float[][] WK_L = Program.WK[i];

                        readData = reader.ReadBytes((Program.NJJ + 1) * 6); // read one vertical column
                        int offset = (Program.NJJ + 1) * 2;
                        Parallel.For(1, Program.NJJ + 2, Program.pOptions, j =>
                        {
                            int index = (j - 1) * 2;
                            UK_L[j][k - 1] = (float)((Int16)(readData[index] | (readData[index + 1] << 8))) * 0.01F; // 19.06.03 Ku: use Bitshift instead of Bitconverter 2 Bytes  = word integer value
                            index += offset;
                            VK_L[j][k - 1] = (float)((Int16)(readData[index] | (readData[index + 1] << 8))) * 0.01F;
                            index += offset;
                            WK_L[j][k] = (float)((Int16)(readData[index] | (readData[index + 1] << 8))) * 0.01F;
                        });
                    }
                }
            }
            else if (header == -3) // Compression format for terrain
            {
                byte[] readData;

                for (int i = 1; i <= Program.NII + 1; i++)
                {
                    for (int j = 1; j <= Program.NJJ + 1; j++)
                    {
                        int KKART = Program.KKART[i][j];
                        if (KKART < 1)
                        {
                            KKART = 1;
                        }
                        readData = reader.ReadBytes((Program.NKK + 2 - KKART) * 6); // read all vertical bytes of one point
                        int index = 0;

                        float[] UK_L = Program.UK[i][j];
                        float[] VK_L = Program.VK[i][j];
                        float[] WK_L = Program.WK[i][j];

                        for (int k = 1; k < KKART; k++)
                        {
                            UK_L[k - 1] = 0;
                            VK_L[k - 1] = 0;
                            WK_L[k] = 0;
                        }
                        for (int k = KKART; k <= Program.NKK + 1; k++)
                        {
                            UK_L[k - 1] = (float)(BitConverter.ToInt16(readData, index) * 0.01F); // 2 Bytes  = word integer value
                            index += 2;
                        }
                        for (int k = KKART; k <= Program.NKK + 1; k++)
                        {
                            VK_L[k - 1] = (float)(BitConverter.ToInt16(readData, index) * 0.01F);
                            index += 2;
                        }
                        for (int k = KKART; k <= Program.NKK + 1; k++)
                        {
                            WK_L[k] = (float)(BitConverter.ToInt16(readData, index) * 0.01F);
                            index += 2;
                        }
                    }
                }
            }
        }

        public static bool CheckIfZippedFile(string filename)
        {
            try
            {
                int zipheader = 0;

                if (File.Exists(filename) == false)
                {
                    return false;
                }

                using (BinaryReader header = new BinaryReader(File.Open(filename, FileMode.Open, FileAccess.Read, FileShare.Read)))
                {
                    zipheader = header.ReadInt32();
                    if (zipheader == ZIP_LEAD_BYTES)
                    {
                        return true;
                    }
                    else
                    {
                        return false;
                    }
                }
            }
            catch
            {
                return false;
            }
        }

    }
}
