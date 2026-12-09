// Folders the elevated helper changes, worked on through ONE handle
// (security review round 7, R7-HOSTKIT-1).
//
// The helper runs as an administrator over folders other accounts can
// rename: the media folder (every account of the PC may, under
// C:\Users\Public), C:\ProgramData (every account may make folders in it).
// Checking a path for links and then opening it again by name to read or
// set its access rules leaves a gap in which the folder can be swapped for
// a junction, and the administrator's change lands on the junction's
// target. So, here:
// * a folder is opened once, the link itself if it is one
//   (FILE_FLAG_OPEN_REPARSE_POINT), without delete sharing (while the
//   handle is held nobody can rename or delete it), and checked ON THAT
//   HANDLE: a folder, not a reparse point, and its final path is the path
//   asked for (so no link anywhere above it either);
// * a folder inside it is opened or made RELATIVE TO THE HELD HANDLE
//   (NtCreateFile with RootDirectory; FILE_CREATE when making, with its
//   access rules given at creation when the caller has them);
// * access rules are read and written through the handle
//   (GetSecurityInfo / SetSecurityInfo), and an empty folder is deleted
//   through it (FileDispositionInfo, which Windows refuses for a folder
//   with anything in it).
// Logs.cs does the same for the log copy (its own copy of the calls, kept
// as it was reviewed).

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace Domovoi.Windows.Helper
{
    // A link (junction, symbolic link) where the helper expected a folder,
    // at the path or above it.
    sealed class LinkFoundException : InvalidOperationException
    {
        public LinkFoundException(string message) : base(message) { }
    }

    static class HeldFolder
    {
        // Extra access a caller asks for on top of what every open has.
        public const uint ReadControl = 0x00020000, WriteDac = 0x00040000, WriteOwner = 0x00080000, Delete = 0x00010000;

        const uint FILE_LIST_DIRECTORY = 0x1, FILE_TRAVERSE = 0x20, FILE_READ_ATTRIBUTES = 0x80, SYNCHRONIZE = 0x00100000;
        // FILE_LIST_DIRECTORY is a data access, so Windows enforces this
        // handle's share mode against later opens (a rename asks for DELETE).
        const uint DirBase = FILE_LIST_DIRECTORY | FILE_TRAVERSE | FILE_READ_ATTRIBUTES | SYNCHRONIZE;
        const uint SHARE_READ = 1, SHARE_WRITE = 2;
        const uint OPEN_EXISTING = 3;
        const uint FLAG_BACKUP_SEMANTICS = 0x02000000, FLAG_OPEN_REPARSE_POINT = 0x00200000;
        const uint ATTR_DIRECTORY = 0x10, ATTR_REPARSE_POINT = 0x400;
        const uint NT_FILE_OPEN = 1, NT_FILE_CREATE = 2;
        const uint NT_DIRECTORY_FILE = 0x1, NT_SYNCHRONOUS_IO_NONALERT = 0x20, NT_OPEN_REPARSE_POINT = 0x00200000;
        const uint OBJ_CASE_INSENSITIVE = 0x40;
        const int STATUS_OBJECT_NAME_COLLISION = unchecked((int)0xC0000035);
        const int STATUS_OBJECT_NAME_NOT_FOUND = unchecked((int)0xC0000034);
        const int STATUS_OBJECT_PATH_NOT_FOUND = unchecked((int)0xC000003A);
        const int ERROR_FILE_NOT_FOUND = 2, ERROR_PATH_NOT_FOUND = 3, ERROR_DIR_NOT_EMPTY = 145;
        const int SE_FILE_OBJECT = 1;
        const uint OWNER_SECURITY_INFORMATION = 0x1, DACL_SECURITY_INFORMATION = 0x4;
        const uint PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000, UNPROTECTED_DACL_SECURITY_INFORMATION = 0x20000000;
        const int FileDispositionInfo = 4;

        [StructLayout(LayoutKind.Sequential)]
        struct BY_HANDLE_FILE_INFORMATION
        {
            public uint FileAttributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME CreationTime, LastAccessTime, LastWriteTime;
            public uint VolumeSerialNumber, FileSizeHigh, FileSizeLow, NumberOfLinks, FileIndexHigh, FileIndexLow;
        }

        [StructLayout(LayoutKind.Sequential)]
        struct UNICODE_STRING { public ushort Length; public ushort MaximumLength; public IntPtr Buffer; }

        [StructLayout(LayoutKind.Sequential)]
        struct OBJECT_ATTRIBUTES
        {
            public int Length;
            public IntPtr RootDirectory;
            public IntPtr ObjectName;
            public uint Attributes;
            public IntPtr SecurityDescriptor;
            public IntPtr SecurityQualityOfService;
        }

        [StructLayout(LayoutKind.Sequential)]
        struct IO_STATUS_BLOCK { public IntPtr Status; public IntPtr Information; }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        static extern bool GetFileInformationByHandle(SafeFileHandle h, out BY_HANDLE_FILE_INFORMATION info);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern uint GetFinalPathNameByHandleW(SafeFileHandle h, StringBuilder path, uint size, uint flags);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern uint GetLongPathNameW(string shortPath, StringBuilder longPath, uint size);

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        static extern bool SetFileInformationByHandle(SafeFileHandle h, int infoClass, ref byte info, uint size);

        [DllImport("ntdll.dll")]
        static extern int NtCreateFile(out SafeFileHandle handle, uint access, ref OBJECT_ATTRIBUTES attrs, out IO_STATUS_BLOCK io,
            IntPtr allocationSize, uint fileAttributes, uint share, uint disposition, uint options, IntPtr ea, uint eaLength);

        [DllImport("ntdll.dll")]
        static extern int RtlNtStatusToDosError(int status);

        [DllImport("advapi32.dll")]
        static extern uint GetSecurityInfo(SafeFileHandle handle, int objectType, uint securityInfo,
            out IntPtr owner, out IntPtr group, out IntPtr dacl, out IntPtr sacl, out IntPtr securityDescriptor);

        [DllImport("advapi32.dll")]
        static extern uint SetSecurityInfo(SafeFileHandle handle, int objectType, uint securityInfo,
            IntPtr owner, IntPtr group, IntPtr dacl, IntPtr sacl);

        [DllImport("advapi32.dll")]
        static extern uint GetSecurityDescriptorLength(IntPtr securityDescriptor);

        [DllImport("kernel32.dll")]
        static extern IntPtr LocalFree(IntPtr mem);

        // -- paths ------------------------------------------------------

        // The path the handle really is, without \\?\.
        public static string FinalPath(SafeFileHandle h)
        {
            var sb = new StringBuilder(1024);
            uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
            if (n == 0 || n >= sb.Capacity) throw new Win32Exception(Marshal.GetLastWin32Error(), "GetFinalPathNameByHandle");
            string p = sb.ToString();
            if (p.StartsWith(@"\\?\UNC\", StringComparison.Ordinal)) return @"\\" + p.Substring(8);
            if (p.StartsWith(@"\\?\", StringComparison.Ordinal)) return p.Substring(4);
            return p;
        }

        // A full path without a trailing \ (a drive root keeps its own).
        public static string Full(string path)
        {
            string p = Path.GetFullPath(path);
            return p.Length > 3 ? p.TrimEnd('\\') : p;
        }

        // A path in the form FinalPath returns (long names, no trailing \).
        static string LongPath(string path)
        {
            string full = Path.GetFullPath(path);
            var sb = new StringBuilder(1024);
            uint n = GetLongPathNameW(full, sb, (uint)sb.Capacity);
            string p = n > 0 && n < sb.Capacity ? sb.ToString() : full;
            return p.Length > 3 ? p.TrimEnd('\\') : p;
        }

        static uint Attributes(SafeFileHandle h)
        {
            BY_HANDLE_FILE_INFORMATION i;
            if (!GetFileInformationByHandle(h, out i)) throw new Win32Exception(Marshal.GetLastWin32Error(), "GetFileInformationByHandle");
            return i.FileAttributes;
        }

        // The checks on a held folder: a folder, not a link, at path (its
        // final path, so nothing above it is a link either).
        public static void Check(SafeFileHandle h, string path) { CheckAt(h, path, LongPath(path)); }

        // The same, against the final path the folder must have (want).
        static void CheckAt(SafeFileHandle h, string path, string want)
        {
            uint a = Attributes(h);
            if ((a & ATTR_REPARSE_POINT) != 0) throw new LinkFoundException(path + " is a link (junction or symbolic link), not a folder; Setup won't work through it");
            if ((a & ATTR_DIRECTORY) == 0) throw new InvalidOperationException(path + " is not a folder");
            string real = FinalPath(h);
            if (!string.Equals(real, want, StringComparison.OrdinalIgnoreCase))
                throw new LinkFoundException(path + " leads to " + real + " (a link on the way); Setup won't work through it");
        }

        // A trusted base folder (one only an administrator can move or link,
        // such as C:\ProgramData), opened THROUGH any link it is or is under,
        // and held; its final path is what the folders below it are held to.
        static SafeFileHandle OpenBase(string path, out string final)
        {
            SafeFileHandle h = CreateFileW(path, DirBase, SHARE_READ | SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, FLAG_BACKUP_SEMANTICS, IntPtr.Zero);
            if (h.IsInvalid)
            {
                int err = Marshal.GetLastWin32Error();
                h.Dispose();
                throw new Win32Exception(err, "can't open " + path);
            }
            try
            {
                if ((Attributes(h) & ATTR_DIRECTORY) == 0) throw new InvalidOperationException(path + " is not a folder");
                final = FinalPath(h).TrimEnd('\\');
                return h;
            }
            catch { h.Dispose(); throw; }
        }

        // The administrators' base for C:\ProgramData\Domovoi and the kept
        // folders: ProgramData itself (an administrator may have moved it
        // behind a junction; nobody else can).
        public static string ProgramDataBase { get { return Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData); } }

        // Open (below) for a folder under the trusted base: links at or above
        // the base are followed (only an administrator can make them), every
        // folder below it is opened relative to the held base and must be a
        // real folder at base's final path plus its own names.
        public static SafeFileHandle OpenUnder(string trustedBase, string path, uint extra, bool make, byte[] sd, Action beforeCreate, out bool created)
        {
            created = false;
            string full = Full(path), bas = Full(trustedBase);
            if (!full.StartsWith(bas + "\\", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("internal: " + full + " is not under " + bas);
            string[] parts = full.Substring(bas.Length + 1).Split('\\');
            string final;
            SafeFileHandle cur = OpenBase(bas, out final);
            try
            {
                string at = bas, want = final;
                for (int i = 0; i < parts.Length; i++)
                {
                    bool last = i == parts.Length - 1;
                    at = Path.Combine(at, parts[i]);
                    want = want + "\\" + parts[i];
                    uint access = last ? extra : 0;
                    SafeFileHandle next = OpenIn(cur, parts[i], access);
                    if (next == null)
                    {
                        if (!make) return null;
                        if (last && beforeCreate != null) beforeCreate();
                        next = CreateIn(cur, parts[i], access, last ? sd : null);
                        if (next != null && last) created = true;
                        if (next == null) next = OpenIn(cur, parts[i], access);
                        if (next == null) throw new IOException(at + " could not be made");
                    }
                    try { CheckAt(next, at, want); }
                    catch { next.Dispose(); throw; }
                    cur.Dispose();
                    cur = next;
                }
                SafeFileHandle result = cur;
                cur = null;
                return result;
            }
            finally { if (cur != null) cur.Dispose(); }
        }

        // -- opening ----------------------------------------------------

        // An existing folder by path, checked (Check), or null when it (or a
        // folder above it) isn't there.
        public static SafeFileHandle TryOpen(string path, uint extra)
        {
            SafeFileHandle h = CreateFileW(path, DirBase | extra, SHARE_READ | SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING,
                FLAG_BACKUP_SEMANTICS | FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
            if (h.IsInvalid)
            {
                int err = Marshal.GetLastWin32Error();
                h.Dispose();
                if (err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND) return null;
                throw new Win32Exception(err, "can't open " + path);
            }
            try { Check(h, path); return h; }
            catch { h.Dispose(); throw; }
        }

        // NAME inside the folder DIR is open on, the link itself if it is
        // one: opened (create false: null when it isn't there) or made
        // (create true, FILE_CREATE: null when the name is taken), with sd
        // (a self-relative security descriptor) as its rules when given.
        // Not checked: the caller runs Check.
        static SafeFileHandle Nt(SafeFileHandle dir, string name, uint extra, bool create, byte[] sd)
        {
            if (name.Length == 0 || name.IndexOfAny(new[] { '\\', '/', ':' }) >= 0 || name == "." || name == "..") throw new ArgumentException("not a plain name: " + name);
            IntPtr buf = Marshal.StringToHGlobalUni(name);
            IntPtr us = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(UNICODE_STRING)));
            GCHandle pin = sd != null ? GCHandle.Alloc(sd, GCHandleType.Pinned) : default(GCHandle);
            bool added = false;
            try
            {
                dir.DangerousAddRef(ref added);
                var u = new UNICODE_STRING();
                u.Length = (ushort)(name.Length * 2);
                u.MaximumLength = (ushort)(name.Length * 2 + 2);
                u.Buffer = buf;
                Marshal.StructureToPtr(u, us, false);
                var oa = new OBJECT_ATTRIBUTES();
                oa.Length = Marshal.SizeOf(typeof(OBJECT_ATTRIBUTES));
                oa.RootDirectory = dir.DangerousGetHandle();
                oa.ObjectName = us;
                oa.Attributes = OBJ_CASE_INSENSITIVE;
                oa.SecurityDescriptor = sd != null ? pin.AddrOfPinnedObject() : IntPtr.Zero;
                IO_STATUS_BLOCK io;
                SafeFileHandle h;
                // Opening: no FILE_DIRECTORY_FILE, so a file or a file link
                // opens too and Check names what it is.
                uint options = NT_OPEN_REPARSE_POINT | NT_SYNCHRONOUS_IO_NONALERT | (create ? NT_DIRECTORY_FILE : 0);
                int st = NtCreateFile(out h, DirBase | extra, ref oa, out io, IntPtr.Zero, 0, SHARE_READ | SHARE_WRITE,
                    create ? NT_FILE_CREATE : NT_FILE_OPEN, options, IntPtr.Zero, 0);
                if (create && st == STATUS_OBJECT_NAME_COLLISION) { h.Dispose(); return null; }
                if (!create && (st == STATUS_OBJECT_NAME_NOT_FOUND || st == STATUS_OBJECT_PATH_NOT_FOUND)) { h.Dispose(); return null; }
                if (st < 0) { h.Dispose(); throw new Win32Exception(RtlNtStatusToDosError(st), (create ? "can't make " : "can't open ") + name); }
                return h;
            }
            finally
            {
                if (added) dir.DangerousRelease();
                if (pin.IsAllocated) pin.Free();
                Marshal.FreeHGlobal(us);
                Marshal.FreeHGlobal(buf);
            }
        }

        public static SafeFileHandle OpenIn(SafeFileHandle dir, string name, uint extra) { return Nt(dir, name, extra, false, null); }

        public static SafeFileHandle CreateIn(SafeFileHandle dir, string name, uint extra, byte[] sd) { return Nt(dir, name, extra, true, sd); }

        // The folder at path, opened through the held handle of the nearest
        // folder above it that exists (checked), every part of the path
        // below that opened or made relative to the one before it, and the
        // folder itself checked (Check). Null when it isn't there and make
        // is false. With make, missing folders on the way are made (with
        // the rules they inherit) and the folder itself gets sd when given;
        // beforeCreate runs just before it is made (the install record notes
        // a change before it happens); created says whether this call made
        // it (false when someone else made it in between: that one is then
        // opened and checked like any existing folder).
        public static SafeFileHandle Open(string path, uint extra, bool make, byte[] sd, Action beforeCreate, out bool created)
        {
            created = false;
            string full = Full(path);
            string name = Path.GetFileName(full);
            string anc = Path.GetDirectoryName(full);
            if (anc == null || name.Length == 0) throw new InvalidOperationException(full + " is a whole drive, not a folder");
            var below = new System.Collections.Generic.List<string>();
            SafeFileHandle cur = TryOpen(anc, 0);
            while (cur == null)
            {
                if (!make) return null;
                string up = Path.GetDirectoryName(anc);
                if (up == null) throw new IOException("the drive of " + full + " isn't there");
                below.Insert(0, Path.GetFileName(anc));
                anc = up;
                cur = TryOpen(anc, 0);
            }
            try
            {
                string at = anc;
                foreach (string part in below)
                {
                    at = Path.Combine(at, part);
                    SafeFileHandle next = OpenIn(cur, part, 0) ?? CreateIn(cur, part, 0, null) ?? OpenIn(cur, part, 0);
                    if (next == null) throw new IOException(at + " could not be made");
                    try { Check(next, at); }
                    catch { next.Dispose(); throw; }
                    cur.Dispose();
                    cur = next;
                }
                SafeFileHandle h = OpenIn(cur, name, extra);
                if (h == null && make)
                {
                    if (beforeCreate != null) beforeCreate();
                    h = CreateIn(cur, name, extra, sd);
                    if (h != null) created = true;
                    else h = OpenIn(cur, name, extra);
                }
                if (h == null) return null;
                try { Check(h, full); return h; }
                catch { h.Dispose(); throw; }
            }
            finally { cur.Dispose(); }
        }

        // -- access rules -----------------------------------------------

        // The folder's access rules (and owner, with owner), read through
        // the handle (opened with ReadControl).
        public static DirectorySecurity ReadSecurity(SafeFileHandle h, bool owner)
        {
            uint info = DACL_SECURITY_INFORMATION | (owner ? OWNER_SECURITY_INFORMATION : 0);
            IntPtr o, g, d, s, sd;
            uint err = GetSecurityInfo(h, SE_FILE_OBJECT, info, out o, out g, out d, out s, out sd);
            if (err != 0) throw new Win32Exception((int)err, "can't read the access rules");
            try
            {
                var bytes = new byte[GetSecurityDescriptorLength(sd)];
                Marshal.Copy(sd, bytes, 0, bytes.Length);
                var sec = new DirectorySecurity();
                sec.SetSecurityDescriptorBinaryForm(bytes, owner ? AccessControlSections.Access | AccessControlSections.Owner : AccessControlSections.Access);
                return sec;
            }
            finally { LocalFree(sd); }
        }

        public static SecurityIdentifier Owner(SafeFileHandle h)
        {
            return ReadSecurity(h, true).GetOwner(typeof(SecurityIdentifier)) as SecurityIdentifier;
        }

        // Writes s's access rules (and its owner, with owner) through the
        // handle (opened with WriteDac, and WriteOwner for the owner), the
        // way .NET's SetAccessControl does: protected or not as s says, and
        // Windows carries the inheritable rules down to what is inside.
        public static void WriteSecurity(SafeFileHandle h, DirectorySecurity s, bool owner)
        {
            var raw = new RawSecurityDescriptor(s.GetSecurityDescriptorBinaryForm(), 0);
            if (raw.DiscretionaryAcl == null) throw new InvalidOperationException("internal: no access list to write");
            var dacl = new byte[raw.DiscretionaryAcl.BinaryLength];
            raw.DiscretionaryAcl.GetBinaryForm(dacl, 0);
            uint info = DACL_SECURITY_INFORMATION
                | ((raw.ControlFlags & ControlFlags.DiscretionaryAclProtected) != 0 ? PROTECTED_DACL_SECURITY_INFORMATION : UNPROTECTED_DACL_SECURITY_INFORMATION);
            byte[] own = null;
            if (owner)
            {
                if (raw.Owner == null) throw new InvalidOperationException("internal: no owner to write");
                own = new byte[raw.Owner.BinaryLength];
                raw.Owner.GetBinaryForm(own, 0);
                info |= OWNER_SECURITY_INFORMATION;
            }
            GCHandle dp = GCHandle.Alloc(dacl, GCHandleType.Pinned);
            GCHandle op = own != null ? GCHandle.Alloc(own, GCHandleType.Pinned) : default(GCHandle);
            try
            {
                uint err = SetSecurityInfo(h, SE_FILE_OBJECT, info, op.IsAllocated ? op.AddrOfPinnedObject() : IntPtr.Zero, IntPtr.Zero, dp.AddrOfPinnedObject(), IntPtr.Zero);
                if (err != 0) throw new Win32Exception((int)err, "can't set the access rules");
            }
            finally
            {
                dp.Free();
                if (op.IsAllocated) op.Free();
            }
        }

        // -- one file in a held folder -------------------------------------

        [DllImport("ntdll.dll")]
        static extern int NtSetInformationFile(SafeFileHandle h, out IO_STATUS_BLOCK io, IntPtr info, uint length, int infoClass);

        const int FileRenameInformation = 10;

        // NAME in the folder DIR is open on, opened so it can be renamed
        // (Delete), the link itself if it is one, and checked: a plain file
        // with one name. Null when it isn't there.
        public static SafeFileHandle OpenFileIn(SafeFileHandle dir, string name)
        {
            SafeFileHandle h = Nt(dir, name, Delete, false, null);
            if (h == null) return null;
            try
            {
                BY_HANDLE_FILE_INFORMATION i;
                if (!GetFileInformationByHandle(h, out i)) throw new Win32Exception(Marshal.GetLastWin32Error(), "GetFileInformationByHandle");
                if ((i.FileAttributes & (ATTR_REPARSE_POINT | ATTR_DIRECTORY)) != 0) throw new LinkFoundException(name + " is a link or a folder, not a plain file");
                if (i.NumberOfLinks != 1) throw new InvalidOperationException(name + " has " + i.NumberOfLinks.ToString(System.Globalization.CultureInfo.InvariantCulture) + " names (hard links)");
                return h;
            }
            catch { h.Dispose(); throw; }
        }

        // Renames the open file to NAME inside the folder DEST is open on
        // (FILE_RENAME_INFORMATION with that folder as RootDirectory: no
        // path is looked up again). Never replaces: a name already there is
        // an error.
        public static void MoveInto(SafeFileHandle file, SafeFileHandle dest, string name)
        {
            if (name.Length == 0 || name.IndexOfAny(new[] { '\\', '/', ':' }) >= 0 || name == "." || name == "..") throw new ArgumentException("not a plain name: " + name);
            int rootOff = IntPtr.Size, lenOff = rootOff + IntPtr.Size, nameOff = lenOff + 4;
            int size = nameOff + name.Length * 2 + 2;
            IntPtr buf = Marshal.AllocHGlobal(size);
            bool added = false;
            try
            {
                for (int k = 0; k < size; k++) Marshal.WriteByte(buf, k, 0);
                dest.DangerousAddRef(ref added);
                Marshal.WriteIntPtr(buf, rootOff, dest.DangerousGetHandle());
                Marshal.WriteInt32(buf, lenOff, name.Length * 2);
                Marshal.Copy(name.ToCharArray(), 0, IntPtr.Add(buf, nameOff), name.Length);
                IO_STATUS_BLOCK io;
                int st = NtSetInformationFile(file, out io, buf, (uint)size, FileRenameInformation);
                if (st < 0) throw new Win32Exception(RtlNtStatusToDosError(st), "can't move the file to " + name);
            }
            finally
            {
                if (added) dest.DangerousRelease();
                Marshal.FreeHGlobal(buf);
            }
        }

        // -- listing ----------------------------------------------------

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandleEx(SafeFileHandle h, int infoClass, IntPtr info, uint size);

        const int FileFullDirectoryInfo = 14, FileFullDirectoryRestartInfo = 15;
        const int ERROR_NO_MORE_FILES = 18;
        // FILE_FULL_DIR_INFO: NextEntryOffset at 0, FileNameLength at 60,
        // FileName at 68.
        const int DirNextOff = 0, DirNameLenOff = 60, DirNameOff = 68;

        // The names in the folder H is open on (opened with list access, as
        // every held folder is), read through the handle itself: never
        // looked up by path again. "." and ".." left out.
        public static List<string> ListNames(SafeFileHandle h)
        {
            var names = new List<string>();
            const int size = 64 * 1024;
            IntPtr buf = Marshal.AllocHGlobal(size);
            try
            {
                int cls = FileFullDirectoryRestartInfo;
                while (true)
                {
                    if (!GetFileInformationByHandleEx(h, cls, buf, size))
                    {
                        int err = Marshal.GetLastWin32Error();
                        if (err == ERROR_NO_MORE_FILES) break;
                        throw new Win32Exception(err, "can't list the folder");
                    }
                    cls = FileFullDirectoryInfo;
                    int off = 0;
                    while (true)
                    {
                        IntPtr e = IntPtr.Add(buf, off);
                        int len = Marshal.ReadInt32(e, DirNameLenOff);
                        string name = Marshal.PtrToStringUni(IntPtr.Add(e, DirNameOff), len / 2);
                        if (name != "." && name != "..") names.Add(name);
                        int next = Marshal.ReadInt32(e, DirNextOff);
                        if (next == 0) break;
                        off += next;
                    }
                }
            }
            finally { Marshal.FreeHGlobal(buf); }
            return names;
        }

        // -- deleting ---------------------------------------------------

        // Marks an open file (OpenFileIn: opened with Delete, checked a plain
        // file) for deletion when its handle closes.
        public static void DeleteOnClose(SafeFileHandle h)
        {
            byte yes = 1;
            if (!SetFileInformationByHandle(h, FileDispositionInfo, ref yes, 1))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "can't delete the file");
        }

        // Marks the folder (opened with Delete) for deletion when its handle
        // closes. False, and nothing changed, when anything is in it.
        public static bool DeleteIfEmpty(SafeFileHandle h)
        {
            byte yes = 1;
            if (SetFileInformationByHandle(h, FileDispositionInfo, ref yes, 1)) return true;
            int err = Marshal.GetLastWin32Error();
            if (err == ERROR_DIR_NOT_EMPTY) return false;
            throw new Win32Exception(err, "can't delete the folder");
        }
    }
}
