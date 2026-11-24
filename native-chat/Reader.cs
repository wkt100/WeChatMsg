using System;
using System.IO;
using System.Drawing;
using System.Windows.Forms;
using System.Collections.Generic;
using System.Threading.Tasks;
using System.Diagnostics;
using System.Linq;

class Reader : Form {
    const string DefaultDir = @"D:\BaiduNetdiskDownload\kxdtk\app\DataBase\Msg";
    readonly string dir;
    readonly ListBox list = new ListBox();
    readonly TextBox search = new TextBox();
    readonly RichTextBox transcript = new RichTextBox();
    readonly Label heading = new Label();
    readonly Button older = new Button(), newer = new Button();
    readonly Font meta = new Font("Microsoft YaHei UI", 9f, FontStyle.Bold);
    readonly List<Peer> peers = new List<Peer>();
    string loadError="";
    int generation, page;
    class Peer {
        public string Id, Name;
        public override string ToString() { return Name; }
    }
    [STAThread] static void Main(string[] args) {
        Application.EnableVisualStyles(); Application.SetCompatibleTextRenderingDefault(false);
        bool benchmark=args.Length==1 && args[0]=="--benchmark";
        var clock=Stopwatch.StartNew();
        var reader=new Reader(args.Length==0 || benchmark ? DefaultDir : args[0]);
        if(benchmark) {
            var timer=new System.Windows.Forms.Timer { Interval=50 };
            timer.Tick+=(s,e)=>{
                bool ready=reader.Text.EndsWith("已就绪");
                if(!ready && reader.loadError.Length==0 && clock.Elapsed.TotalSeconds<20)return;
                timer.Stop(); reader.Refresh();
                File.WriteAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"measurement.txt"),
                    string.Format("ready={0} elapsed_ms={1} working_set_MiB={2:F1}",ready,clock.ElapsedMilliseconds,Process.GetCurrentProcess().WorkingSet64/1048576.0)+" "+reader.loadError);
                reader.Close();
            }; timer.Start();
        }
        Application.Run(reader);
    }
    Reader(string folder) {
        dir=folder; Text="留痕 · 聊天档案"; Size=new Size(1050,720); MinimumSize=new Size(720,480);
        StartPosition=FormStartPosition.CenterScreen; Font=new Font("Microsoft YaHei UI",10);
        var split=new SplitContainer { Dock=DockStyle.Fill, SplitterWidth=3, BackColor=Color.FromArgb(214,225,219) };
        Controls.Add(split); split.SplitterDistance=270;
        var left=split.Panel1; left.BackColor=Color.FromArgb(239,245,241); left.Padding=new Padding(16);
        list.Dock=DockStyle.Fill; list.BorderStyle=BorderStyle.None; list.BackColor=left.BackColor; list.ItemHeight=32; list.DrawMode=DrawMode.OwnerDrawFixed;
        list.DrawItem+=(s,e)=>{ if(e.Index<0)return; bool selected=(e.State&DrawItemState.Selected)!=0;
            using(var b=new SolidBrush(selected?Color.FromArgb(33,98,77):left.BackColor))e.Graphics.FillRectangle(b,e.Bounds);
            TextRenderer.DrawText(e.Graphics,list.Items[e.Index].ToString(),Font,Rectangle.Inflate(e.Bounds,-8,0),selected?Color.White:Color.FromArgb(34,51,44),TextFormatFlags.VerticalCenter|TextFormatFlags.EndEllipsis|TextFormatFlags.NoPrefix); };
        search.Dock=DockStyle.Top; search.AccessibleName="筛选会话";
        var caption=new Label { Text="会话   /   搜索", Dock=DockStyle.Top, Height=40, Font=new Font(Font,FontStyle.Bold) };
        left.Controls.Add(list);left.Controls.Add(search);left.Controls.Add(caption);
        var right=split.Panel2;right.Padding=new Padding(24,16,24,12);right.BackColor=Color.White;
        heading.Dock=DockStyle.Top;heading.Height=54;heading.Font=new Font(Font.FontFamily,16,FontStyle.Bold);heading.Text="正在读取会话…";heading.AutoEllipsis=true;
        transcript.Dock=DockStyle.Fill;transcript.ReadOnly=true;transcript.BackColor=Color.White;transcript.BorderStyle=BorderStyle.None;transcript.DetectUrls=false;transcript.Font=new Font(Font.FontFamily,11);
        var nav=new FlowLayoutPanel { Dock=DockStyle.Bottom, Height=42 };older.Text="更早消息";newer.Text="较新消息";
        foreach(var b in new[]{older,newer}) {b.AutoSize=true;b.FlatStyle=FlatStyle.Flat;b.Enabled=false;nav.Controls.Add(b);}
        right.Controls.Add(transcript);right.Controls.Add(heading);right.Controls.Add(nav);
        search.TextChanged+=(s,e)=>Filter(); list.SelectedIndexChanged+=async(s,e)=>{page=0;await ShowPage();};
        older.Click+=async(s,e)=>{page++;await ShowPage();};newer.Click+=async(s,e)=>{page--;await ShowPage();};
        Shown+=async(s,e)=>{try {var loaded=await Task.Run(()=>LoadPeers());peers.AddRange(loaded); Filter();}catch(Exception ex){loadError=ex.GetType().Name+": "+ex.Message;heading.Text="无法读取会话";transcript.Text=dir+Environment.NewLine+ex.Message;}};
    }
    List<Peer> LoadPeers() {
        var names=new Dictionary<string,string>();
        var path=Path.Combine(dir,"MicroMsg.db");
        if(File.Exists(path)) using(var contacts=new Archive(path)) {
            foreach(var row in contacts.Read("SELECT UserName,coalesce(nullif(Remark,''),nullif(NickName,''),UserName) FROM Contact")) names[row[0]]=row[1];
        }
        using(var messages=new Archive(Path.Combine(dir,"MSG.db"))) {
            return messages.Read("SELECT StrTalker FROM MSG WHERE StrTalker <> '' GROUP BY StrTalker ORDER BY max(CreateTime) DESC").Select(row=>new Peer{Id=row[0],Name=names.ContainsKey(row[0])?names[row[0]]:row[0]}).ToList();
        }
    }
    void Filter() {
        list.BeginUpdate();list.Items.Clear();foreach(var p in peers) if((p.Name+" "+p.Id).IndexOf(search.Text,StringComparison.OrdinalIgnoreCase)>=0)list.Items.Add(p);list.EndUpdate();
        if(list.Items.Count>0)list.SelectedIndex=0;else {generation++;heading.Text="没有匹配的会话";transcript.Clear();older.Enabled=newer.Enabled=false;}
    }
    async Task ShowPage() {
        int ticket=++generation;var peer=list.SelectedItem as Peer;if(peer==null)return;
        int offset=page*80;older.Enabled=newer.Enabled=false;heading.Text=peer.Name;transcript.Text="正在读取…";
        try {
            var rows=await Task.Run(()=>{using(var db=new Archive(Path.Combine(dir,"MSG.db")))return db.Read("SELECT IsSender,datetime(CreateTime,'unixepoch','localtime'),Type,CASE WHEN Type IN (1,10000) THEN StrContent ELSE '' END FROM MSG WHERE StrTalker=?1 ORDER BY CreateTime DESC,rowid DESC LIMIT 81 OFFSET ?2",peer.Id,offset.ToString());});
            if(ticket!=generation||IsDisposed)return;
            bool more=rows.Count>80;if(more)rows.RemoveAt(80);rows.Reverse(); transcript.Clear();
            foreach(var row in rows) {
                bool own=row[0]=="1";transcript.SelectionAlignment=own?HorizontalAlignment.Right:HorizontalAlignment.Left;
                transcript.SelectionFont=meta;transcript.SelectionColor=own?Color.SeaGreen:Color.SlateGray;
                transcript.AppendText((own?"我":peer.Name)+"   "+row[1]+"\n");
                transcript.SelectionFont=transcript.Font;transcript.SelectionColor=Color.FromArgb(28,49,40);
                string body=row[3];if(string.IsNullOrEmpty(body))body=row[2]=="3"?"[图片]":row[2]=="34"?"[语音]":row[2]=="43"?"[视频]":"[消息类型 "+row[2]+"]";
                transcript.AppendText(body+"\n\n");
            }
            transcript.SelectionStart=transcript.TextLength;transcript.ScrollToCaret();older.Enabled=more;newer.Enabled=page>0;
            Text="留痕 · 聊天档案 · 已就绪";
        } catch(Exception ex){loadError=ex.GetType().Name+": "+ex.Message;if(ticket==generation){transcript.Text=ex.Message;newer.Enabled=page>0;}}
    }
}
