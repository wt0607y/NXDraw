// NX 12 and later. NX_DRAW_FIXTURE_DIR must be a new or empty directory.
using System;
using System.IO;
using System.Globalization;
using System.Collections.Generic;
using System.Text;
using NXOpen;
using NXOpen.UF;

public class MakeDrawingFixtures
{
    static Session session = Session.GetSession();
    static UFSession uf = UFSession.GetUFSession();
    static string folder;
    static readonly CultureInfo invariant = CultureInfo.InvariantCulture;
    static readonly List<string> faceTable = new List<string> {
        "part\tgolden_feat_id\tbody_journal_id\tface_journal_id\tsurface_type\tx\ty\tz\tdiameter_mm"
    };

    static string Number(double value) { return value.ToString("R", invariant); }
    static void Attr(NXObject obj, string key, string value) {
        obj.SetUserAttribute(key, -1, value, Update.Option.Now);
    }
    static Part New(string name) {
        return session.Parts.NewDisplay(Path.Combine(folder, name + ".prt"), Part.Units.Millimeters);
    }
    static void Block(double x, double y, double z) {
        Block(FeatureSigns.Nullsign, new double[3], x, y, z);
    }
    static void Block(FeatureSigns sign, double[] origin, double x, double y, double z) {
        Tag feature;
        uf.Modl.CreateBlock1(sign, origin, new[]{Number(x),Number(y),Number(z)}, out feature);
    }
    static void Cylinder(FeatureSigns sign, double x, double y, double z, double h, double d) {
        Tag feature;
        uf.Modl.CreateCyl1(sign, new[]{x,y,z}, Number(h), Number(d), new double[]{0,0,1}, out feature);
    }
    static void Cut(double x, double y, double z, double height, double diameter) {
        Cylinder(FeatureSigns.Negative, x, y, z, height, diameter);
    }
    static bool Same(double a, double b) { return Math.Abs(a-b) < 0.001; }

    // Assign the design role only after NX has made the geometry. The registered
    // source face identifiers are later checked against actual Extract output.
    static void Finish(Part part, string id, string label, string material, double density, bool housing, bool plate, bool bracket=false) {
        Body body = null;
        foreach (Body candidate in part.Bodies) {
            if (!candidate.IsSolidBody) continue;
            if (body != null) throw new Exception("Fixture should contain one solid.");
            body = candidate;
        }
        if (body==null) throw new Exception("Fixture has no solid.");
        ReferenceSet model = null;
        foreach (ReferenceSet set in part.GetAllReferenceSets()) if (set.Name=="MODEL") model=set;
        if (model == null) { model = part.CreateReferenceSet(); model.SetName("MODEL"); }
        bool present=false;
        foreach (NXObject m in model.AskAllDirectMembers()) if (m.Tag==body.Tag) present=true;
        if (!present) model.AddObjectsToReferenceSet(new NXObject[]{body});
        present=false;
        foreach (NXObject m in model.AskAllDirectMembers()) if (m.Tag==body.Tag) present=true;
        if (!present) throw new Exception("MODEL omitted the solid.");
        double[] accuracy = new double[11], props = new double[47], stats = new double[13];
        accuracy[0] = .999;
        uf.Modl.AskMassProps3d(new[]{body.Tag}, 1, 1, 4, 0.0, 1, accuracy, props, stats);
        if (!(props[1] > 0)) throw new Exception("Unable to measure fixture volume.");
        Attr(part,"DB_PART_NO",id); Attr(part,"DB_PART_NAME",label);
        Attr(part,"MATERIALS",material); Attr(part,"MATERIAL",material);
        Attr(part,"FINISH","自然色阳极氧化"); Attr(part,"WEIGHT",(props[1]*density).ToString("0.000", invariant));
        foreach (Face face in body.GetFaces()) {
            int type,sense; double radius,last;
            double[] p=new double[3], n=new double[3], box=new double[6];
            uf.Modl.AskFaceData(face.Tag,out type,p,n,box,out radius,out last,out sense);
            double d=2*radius;
            string fid=null,role=null,priority=null,group=null,fastener=null;
            double pitch=0;
            if (type==22 && Math.Abs(n[2])>.999 && Same(box[2],0)) {
                fid="F_01"; role="Main_Mounting_Face"; priority="B_Primary_Datum";
            } else if (!housing && type==22 && Math.Abs(n[0])>.999 && Same(box[0],0)) {
                fid="F_02"; role="Locating_Face"; priority="B_Primary_Datum";
            } else if (!housing && type==22 && Math.Abs(n[1])>.999 && Same(box[1],0)) {
                fid="F_03"; role="Locating_Face"; priority="B_Primary_Datum";
            } else if (bracket && type==22 && Math.Abs(n[1])>.999 && Same(box[1],78)) {
                fid="F_06"; role="Locating_Face"; priority="B_Primary_Datum";
            } else if (type==16) {
                if (housing && Same(d,62)) { fid="F_02"; role="Bearing_Bore"; priority="A_Critical_Fit"; }
                if (housing && Same(d,70)) { fid="F_03"; role="Spigot_Clearance"; priority="B_Primary_Datum"; }
                if (housing && Same(d,4.4)) { fid="F_04"; role="Bolt_Clearance"; priority="C_Clearance_Assembly"; group="bolts"; pitch=80; fastener="M4"; }
                if (housing && Same(d,4)) { fid="F_05"; role="Dowel_Press"; priority="A_Critical_Fit"; group="dowels"; pitch=80; }
                if (!housing && !plate && Same(d,20)) { fid="F_04"; role="Pivot_Bore"; priority="A_Critical_Fit"; group="pivots"; }
                if (plate && Same(d,6.6)) { fid="F_04"; role="Bolt_Clearance"; priority="C_Clearance_Assembly"; group="bolts"; fastener="M6"; }
                if (plate && Same(d,24)) { fid="F_05"; role="Locating_Bore"; priority="B_Primary_Datum"; }
                if (bracket && Same(d,18)) { fid="F_04"; role="Locating_Bore"; priority="B_Primary_Datum"; }
            }
            if (fid==null) continue;
            Attr(face,"NX_DRAW_ROLE",role); Attr(face,"NX_DRAW_PRIORITY",priority);
            if (group!=null) Attr(face,"NX_DRAW_PATTERN_ID",group);
            if (pitch>0) face.SetUserAttribute("NX_DRAW_PCD_MM",-1,pitch,Update.Option.Now);
            if (fastener!=null) Attr(face,"NX_DRAW_FASTENER_SPEC",fastener);
            faceTable.Add(String.Join("\t",new[]{part.Leaf,fid,body.JournalIdentifier,face.JournalIdentifier,
                type.ToString(),Number(p[0]),Number(p[1]),Number(p[2]),Number(d)}));
        }
        using (PartSaveStatus result = part.Save(BasePart.SaveComponents.False,BasePart.CloseAfterSave.False)) {
            if (result.NumberUnsavedParts != 0) throw new Exception("NX did not save " + part.Leaf);
        }
    }

    public static void Main(string[] args) {
        folder=Environment.GetEnvironmentVariable("NX_DRAW_FIXTURE_DIR");
        if (String.IsNullOrEmpty(folder) || !Path.IsPathRooted(folder)) throw new ArgumentException("Provide NX_DRAW_FIXTURE_DIR.");
        Directory.CreateDirectory(folder);
        if (Directory.GetFileSystemEntries(folder).Length>0) throw new IOException("Expected an empty directory: "+folder);
        if (Environment.GetEnvironmentVariable("NX_DRAW_DATUM_FIXTURE")=="1") {
            Part bracket=New("Offset_Bracket");
            Block(126,78,18);
            Block(FeatureSigns.Negative,new[]{90.0,48.0,-1.0},38,32,20);
            Cut(49,39,-1,20,18);
            Finish(bracket,"NXD-004","缺角定位支架","6061-T6",2700,false,false,true);
            File.WriteAllLines(Path.Combine(folder,"source_faces.tsv"),faceTable.ToArray(),new UTF8Encoding(false));
            return;
        }
        Part p=New("Hip_Housing_L");
        Cylinder(FeatureSigns.Nullsign,0,0,0,12,96);
        Cylinder(FeatureSigns.Positive,0,0,12,26,74);
        Cut(0,0,-1,40,52); Cut(0,0,-1,5,70); Cut(0,0,26,13,62);
        for(int k=0;k<8;++k) {
            double angle=(22.5+45*k)*Math.PI/180;
            Cut(40*Math.Cos(angle),40*Math.Sin(angle),-1,14,4.4);
        }
        Cut(-40,0,-1,9,4); Cut(40,0,-1,9,4);
        Finish(p,"NXD-001","关节壳体","7075-T6",2810,true,false);
        p=New("Robot_Link");
        Block(360,70,20); Cut(30,35,-1,22,20); Cut(330,35,-1,22,20);
        Finish(p,"NXD-002","长连杆","6061-T6",2700,false,false);
        p=New("Mounting_Plate");
        Block(140,90,16);
        foreach(double x in new[]{20.0,120.0}) foreach(double y in new[]{15.0,75.0}) Cut(x,y,-1,18,6.6);
        Cut(70,45,8,9,24);
        Finish(p,"NXD-003","安装板","6061-T6",2700,false,true);
        File.WriteAllLines(Path.Combine(folder,"source_faces.tsv"),faceTable.ToArray(),new UTF8Encoding(false));
    }
    public static int GetUnloadOption(string arg) { return (int)Session.LibraryUnloadOption.Immediately; }
}
