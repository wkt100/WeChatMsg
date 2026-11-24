using System;
using System.IO;
using System.Collections.Generic;
using System.Runtime.InteropServices;

internal sealed class Archive : IDisposable
{
    private IntPtr db;
    const string Dll = "winsqlite3.dll";
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_open_v2(byte[] path, out IntPtr db, int flags, IntPtr vfs);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl, CharSet=CharSet.Unicode, ExactSpelling=true)] static extern int sqlite3_prepare16_v2(IntPtr db, string query, int size, out IntPtr statement, IntPtr tail);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl, CharSet=CharSet.Unicode, ExactSpelling=true)] static extern int sqlite3_bind_text16(IntPtr statement, int index, string value, int size, IntPtr destructor);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_step(IntPtr statement);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl)] static extern IntPtr sqlite3_column_text16(IntPtr statement, int i);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_column_count(IntPtr statement);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_finalize(IntPtr statement);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_close(IntPtr db);
    [DllImport(Dll, CallingConvention=CallingConvention.Cdecl)] static extern IntPtr sqlite3_errmsg16(IntPtr db);
    public Archive(string path) {
        var bytes = System.Text.Encoding.UTF8.GetBytes(path + "\0");
        if (sqlite3_open_v2(bytes, out db, 1, IntPtr.Zero) != 0) {
            var e = Error(); Dispose(); throw e;
        }
        try { Read("PRAGMA temp_store=MEMORY"); } catch { Dispose(); throw; }
    }
    Exception Error() { return new IOException(Marshal.PtrToStringUni(sqlite3_errmsg16(db))); }
    public List<string[]> Read(string sql, params string[] args) {
        IntPtr statement;
        if (sqlite3_prepare16_v2(db, sql, -1, out statement, IntPtr.Zero) != 0) throw Error();
        try {
            for (int i=0; i<args.Length; i++)
                if (sqlite3_bind_text16(statement,i+1,args[i],-1,new IntPtr(-1))!=0) throw Error();
            var result = new List<string[]>(); int code;
            while ((code=sqlite3_step(statement))==100) {
                var row=new string[sqlite3_column_count(statement)];
                for(int i=0;i<row.Length;i++) row[i]=Marshal.PtrToStringUni(sqlite3_column_text16(statement,i)) ?? "";
                result.Add(row);
            }
            if (code!=101) throw Error(); return result;
        } finally { sqlite3_finalize(statement); }
    }
    public void Dispose() { if(db!=IntPtr.Zero) { sqlite3_close(db); db=IntPtr.Zero; } }
}
