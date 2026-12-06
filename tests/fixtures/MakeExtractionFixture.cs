// NX12 / DC2606 journal. Only creates new parts in an empty fixture directory.
using System;
using System.IO;
using NXOpen;
using NXOpen.Assemblies;
using NXOpen.Features;
using NXOpen.Positioning;
using NXOpen.UF;

public class MakeExtractionFixture
{
    static Session session = Session.GetSession();
    static UFSession uf = UFSession.GetUFSession();
    static string output;

    static Part NewPart(string name, Part.Units units)
    {
        return session.Parts.NewDisplay(Path.Combine(output, name + ".prt"), units);
    }

    static void Save(Part p)
    {
        p.Save(BasePart.SaveComponents.True, BasePart.CloseAfterSave.False).Dispose();
    }

    static void Block(double[] origin, string[] sizes, FeatureSigns sign)
    {
        Tag feature;
        uf.Modl.CreateBlock1(sign, origin, sizes, out feature);
    }

    static void Drill(double x, double y, double z, string depth, string diameter)
    {
        Tag feature;
        uf.Modl.CreateCyl1(FeatureSigns.Negative, new[] {x,y,z}, depth, diameter,
                           new double[]{0,0,1}, out feature);
    }

    static Face PlaneAtZ(Part p, double z)
    {
        foreach (Body body in p.Bodies)
        foreach (Face f in body.GetFaces()) {
            if (f.SolidFaceType != Face.FaceType.Planar) continue;
            int type, sense;
            double radius, last;
            double[] pt = new double[3], normal = new double[3], box = new double[6];
            uf.Modl.AskFaceData(f.Tag, out type, pt, normal, box, out radius, out last, out sense);
            if (Math.Abs(normal[2]) > .999 && Math.Abs(pt[2] - z) < .0001) return f;
        }
        throw new InvalidOperationException("Missing fixture plane at " + z);
    }

    static Component Add(Part parent, Part child, string name, Point3d origin, bool rotate)
    {
        Matrix3x3 orientation = new Matrix3x3();
        orientation.Xx = orientation.Yy = rotate ? -1.0 : 1.0;
        orientation.Zz = 1.0;
        PartLoadStatus status;
        Component result = parent.ComponentAssembly.AddComponent(child, "Entire Part", name,
                                      origin, orientation, -1, out status);
        status.Dispose();
        return result;
    }

    static void Mate(Part top, Component plate, Face baseFace, Component bracket, Face seatFace)
    {
        ComponentPositioner p = top.ComponentAssembly.Positioner;
        p.BeginAssemblyConstraints();
        try {
            ComponentNetwork n = (ComponentNetwork)p.EstablishNetwork();
            n.SetMovingGroup(new NXObject[]{plate});
            Constraint c = p.CreateConstraint(true);
            c.ConstraintType = Constraint.Type.Touch;
            c.ConstraintAlignment = Constraint.Alignment.ContraAlign;
            c.CreateConstraintReference(plate, plate.FindOccurrence(baseFace), false, false);
            c.CreateConstraintReference(bracket, bracket.FindOccurrence(seatFace), false, false);
            n.AddConstraint(c);
            n.Solve();
            n.ApplyToModel();
        } finally {
            p.ClearNetwork();
            p.EndAssemblyConstraints();
        }
    }

    public static void Main(string[] args)
    {
        output = Environment.GetEnvironmentVariable("NX_DRAW_FIXTURE_DIR");
        if (String.IsNullOrEmpty(output) || !Path.IsPathRooted(output))
            throw new ArgumentException("Specify an absolute NX_DRAW_FIXTURE_DIR");
        Directory.CreateDirectory(output);
        if (Directory.GetFileSystemEntries(output).Length != 0)
            throw new IOException("Fixture directory must be empty: " + output);

        Part inch = NewPart("inch_plate", Part.Units.Inches);
        Block(new double[]{0,0,0}, new[]{"2","1",".5"}, FeatureSigns.Nullsign);
        Drill(1,.5,-.1,".8",".25");
        Face bottom = PlaneAtZ(inch, 0);
        Save(inch);

        Part mm = NewPart("metric_bracket", Part.Units.Millimeters);
        Block(new double[]{0,0,0}, new[]{"40","30","10"}, FeatureSigns.Nullsign);
        Block(new double[]{-1,12,-1}, new[]{"13","8","12"}, FeatureSigns.Negative);
        Drill(15.2,15,-1,"12","6");
        Drill(22.2,15,-1,"12","6");
        mm.SetUserAttribute("NX_DRAW_MATERIAL",-1,"Fixture Al",Update.Option.Now);
        mm.SetUserAttribute("FINISH",-1,"Fixture anodize",Update.Option.Now);
        Face topFace = PlaneAtZ(mm,10);
        Save(mm);

        Part top = NewPart("mixed_assembly", Part.Units.Millimeters);
        Component first = Add(top, inch, "inch_plate", new Point3d(0,0,0), false);
        Add(top, inch, "inch_plate", new Point3d(120,60,0), true);
        Component bracket = Add(top, mm, "metric_bracket", new Point3d(0,0,-10), false);
        Mate(top,first,bottom,bracket,topFace);
        Save(top);
        File.WriteAllText(Path.Combine(output,"fixture-ready.txt"),
            "mixed_assembly_mm 120 60 22.7\ninch_mm 50.8 25.4 12.7\nhole_mm 6.35\nnotch_wall_mm 0.2\nneighbor_center_mm 7\nexplicit_instances 1\n");
    }
    public static int GetUnloadOption(string arg) { return (int)Session.LibraryUnloadOption.Immediately; }
}
