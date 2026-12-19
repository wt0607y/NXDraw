"""NX 12 journal to generate the draftable native-test coupon."""
import os
import sys
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities

sys.path.insert(0, os.environ['NXDRAW_HANDOFF_SCRIPTS'])
from job_files import write_json
from nx_views import close_part, save_part


def main():
    result = {'status': 'ERROR'}
    target = os.environ['NXDRAW_HANDOFF_OUT']
    path = os.path.join(os.path.dirname(target), 'native_coupon.prt')
    try:
        if os.path.exists(path):
            raise ValueError('Use a new fixture directory')
        part = NXOpen.Session.GetSession().Parts.NewDisplay(path, NXOpen.Part.Units.Millimeters)
        origin = NXOpen.Point3d(0., 0., 0.)
        nil = NXOpen.Features.Feature.Null
        builder = part.Features.CreateBlockFeatureBuilder(nil)
        try:
            builder.SetOriginAndLengths(origin, '60', '40', '12')
            block = builder.CommitFeature()
        finally:
            builder.Destroy()
        body, = block.GetBodies()
        edge, = [e for e in body.GetEdges() if all(abs(v.X - 60.) < .001 and abs(v.Y - 40.) < .001
                                                   for v in e.GetVertices())]
        builder = part.Features.CreateChamferBuilder(nil)
        try:
            builder.FirstOffset = '1.5'
            collector = part.ScCollectors.CreateCollector()
            collector.ReplaceRules([part.ScRuleFactory.CreateRuleEdgeDumb([edge])], False)
            builder.SmartCollector = collector
            chamfer = builder.CommitFeature()
        finally:
            builder.Destroy()
        result['chamfer'] = [face.JournalIdentifier for face in chamfer.GetFaces()]
        builder = part.Features.CreateHolePackageBuilder(NXOpen.Features.HolePackage.Null)
        try:
            builder.Type = NXOpen.Features.HolePackageBuilder.Types.GeneralHole
            builder.GeneralHoleForm = NXOpen.Features.HolePackageBuilder.HoleForms.Counterbored
            builder.HoleDepthLimitOption = NXOpen.Features.HolePackageBuilder.HoleDepthLimitOptions.ThroughBody
            builder.GeneralCounterboreHoleDiameter.RightHandSide = '6'
            builder.GeneralCounterboreDiameter.RightHandSide = '10'
            builder.GeneralCounterboreDepth.RightHandSide = '3'
            builder.GeneralCounterboreHoleDepth.RightHandSide = '12'
            builder.Tolerance = 0.01
            builder.BooleanOperation.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
            builder.BooleanOperation.SetTargetBodies([body])
            xyz = NXOpen.Point3d(25., 20., 12.)
            point = part.Points.CreatePoint(xyz)
            rule = part.ScRuleFactory.CreateRuleCurveDumbFromPoints([point])
            builder.HolePosition.SetAllowedEntityTypes(NXOpen.Section.AllowTypes.OnlyPoints)
            builder.HolePosition.AddToSection([rule], NXOpen.NXObject.Null, NXOpen.NXObject.Null,
                                              NXOpen.NXObject.Null, xyz, NXOpen.Section.Mode.Create, False)
            projection = builder.ProjectionDirection
            projection.ProjectDirectionMethod = NXOpen.GeometricUtilities.ProjectionOptions.DirectionType.Vector
            projection.ProjectVector = part.Directions.CreateDirection(xyz, NXOpen.Vector3d(0.,0.,-1.),
                                                                       NXOpen.SmartObject.UpdateOption.WithinModeling)
            hole = builder.CommitFeature()
        finally:
            builder.Destroy()
        result['hole'] = [face.JournalIdentifier for face in hole.GetFaces()]
        ref = next((r for r in part.GetAllReferenceSets() if r.Name == 'MODEL'), None)
        if ref is None:
            ref = part.CreateReferenceSet()
            ref.SetName('MODEL')
        if body.Tag not in {obj.Tag for obj in ref.AskAllDirectMembers()}:
            ref.AddObjectsToReferenceSet([body])
        for name, value in [('MATERIALS', '铝合金'), ('DB_PART_NO', 'NXD-T2'),
                            ('DB_PART_NAME', '倒角孔测试样件'), ('WEIGHT', '0.077')]:
            part.SetUserAttribute(name, -1, value, NXOpen.Update.Option.Now)
        result['attributes'] = [[attribute.Title, attribute.StringValue] for attribute in part.GetUserAttributes()]
        save_part(part)
        close_part(part)
        result.update(status='OK', master=path)
    except Exception:
        result['traceback'] = traceback.format_exc()
    write_json(target, result)
    return 0 if result['status'] == 'OK' else 1


if __name__ == '__main__':
    if main():
        raise RuntimeError("Native annotation fixture creation failed. See the fixture report.")
