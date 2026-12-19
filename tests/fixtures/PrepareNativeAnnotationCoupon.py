"""Build the native annotation acceptance plan from fresh coupon extraction."""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO,'skills','nx-iso-drafting','scripts'))
from job_files import read_json, write_json


def main():
    source, target, mode = sys.argv[1:]
    context = read_json(source)
    features = context['features']
    envelope = next(f for f in features if f['type'] == 'OverallEnvelope')
    chamfer = next(f for f in features if f['feature_name'] == 'CHAMFER')
    hole = next(f for f in features if f.get('diameter_mm') == 6.)
    counterbore = next(f for f in features if f.get('diameter_mm') == 10.)
    base = next(f for f in features if f.get('normal') == [0., 0., -1.] and f['area_mm2'] > 1000.)

    def dim(index, feat, kind, nominal, view, side, **attributes):
        row = dict(dim_id='D_{:02d}'.format(index), feat_id=feat['feat_id'], dim_type=kind,
                   nominal=nominal, view_id=view, quadrant_hint=side, upper_tol=None, lower_tol=None,
                   iso_fit_code=None, modifier='NONE', is_ted=False, is_reference=False)
        row.update(attributes)
        return row

    plan = dict(part_name=context['part_name'], master_model_mode=True, template_kind='A3_PART_58',
                sheet_size='A3', standard='ISO 8015 / ISO 22081:2021', projection_method='ISO_FIRST_ANGLE',
                general_tolerance=dict(standard='ISO 22081:2021', general_profile_mm=.2,
                                       general_size_tol_mm=.15, profile_datums=['A']),
                sheet_scale='1:1', sheets=[dict(sheet_id='MAIN', name='MAIN', sheet_scale='1:2'),
                                            dict(sheet_id='DETAIL', name='DETAIL', sheet_scale='1:1')],
                views=[dict(view_id='V_FRONT', type='Front', sheet_id='MAIN', projection_direction=[0,0,1],
                            purpose='轮廓与倒角'),
                       dict(view_id='V_THICK', type='Top', sheet_id='MAIN', projection_direction=[0,-1,0],
                            parent_view_id='V_FRONT', purpose='厚度'),
                       dict(view_id='V_DETAIL', type='Detail', sheet_id='DETAIL', projection_direction=[0,0,1],
                            parent_view_id='V_FRONT', detail_center_feat_id=hole['feat_id'], detail_radius_mm=13.,
                            local_scale='2:1', purpose='沉孔局部放大')],
                datums=[dict(datum_label='A', feat_id=base['feat_id'], view_id='V_THICK', attach_target='SURFACE_EDGE',
                             dof_constrained=['Tz','Rx','Ry'], reason='底面定位')],
                dimensions=[dim(1,envelope,'OverallEnvelope',60.,'V_FRONT','Top'),
                            dim(2,envelope,'OverallEnvelope',40.,'V_FRONT','Left'),
                            dim(3,envelope,'OverallEnvelope',12.,'V_THICK','Left'),
                            dim(4,chamfer,'Chamfer',1.5,'V_FRONT','Right'),
                            dim(5,hole,'Diameter',6.,'V_DETAIL','Right',use_hole_callout=True),
                            dim(6,counterbore,'Diameter',10.,'V_FRONT','Bottom')],
                gdt_frames=[], surface_finish=[],
                local_notes=[dict(note_id='N_01', feat_id=counterbore['feat_id'], view_id='V_DETAIL',
                                  quadrant_hint='Top', text='沉孔口去毛刺 R0.1 最大')],
                general_notes=['ISO 8015；ISO 22081:2021 未注面轮廓度 ⌓ 0.2 | A |，未注线性尺寸公差 ±0.15 mm。'])
    if mode == 'limits':
        plan['dimensions'][4].update(upper_tol=.05, lower_tol=0.)
    write_json(target, plan)
    return 0


if __name__ == '__main__':
    sys.exit(main())
