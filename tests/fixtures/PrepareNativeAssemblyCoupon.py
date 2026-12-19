import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0,os.path.join(REPO,'skills','nx-iso-drafting','scripts'))
from job_files import read_json,write_json


def main():
    source,target = sys.argv[1:]
    context = read_json(source)
    features = context['features']
    envelope = next(f for f in features if f['type']=='OverallEnvelope')
    datum = next(f for f in features if f.get('normal') == [0.,0.,1.] and f['centroid_mm'][0] < 60)
    sizes=[]
    def add(feature,kind,nominal,view,quadrant):
        sizes.append(dict(dim_id='D_{:02d}'.format(len(sizes)+1),feat_id=feature['feat_id'],dim_type=kind,
                          nominal=nominal,view_id=view,quadrant_hint=quadrant,upper_tol=None,lower_tol=None,
                          iso_fit_code=None,modifier='NONE',is_ted=False,is_reference=False))
    add(envelope,'OverallEnvelope',140.,'V_FRONT','Top')
    add(envelope,'OverallEnvelope',40.,'V_FRONT','Left')
    add(envelope,'OverallEnvelope',12.,'V_THICK','Left')
    plan = dict(part_name=context['part_name'],master_model_mode=True,template_kind='A3_ASM_58',
                sheet_size='A3',standard='ISO 8015 / ISO 22081:2021',projection_method='ISO_FIRST_ANGLE',sheet_scale='1:1',
                general_tolerance=dict(standard='ISO 22081:2021',general_profile_mm=.2,general_size_tol_mm=.15,profile_datums=['A']),
                views=[dict(view_id='V_FRONT',type='Front',projection_direction=[0,0,1],purpose='装配俯视'),
                       dict(view_id='V_THICK',type='Top',parent_view_id='V_FRONT',projection_direction=[0,-1,0],purpose='装配立面')],
                datums=[dict(datum_label='A',feat_id=datum['feat_id'],view_id='V_THICK',attach_target='SURFACE_EDGE',
                             dof_constrained=['Tz','Rx','Ry'],reason='样件接触基面')],
                dimensions=sizes,gdt_frames=[],surface_finish=[],
                datum_targets=[dict(target_id='A1',datum_label='A',feat_id=datum['feat_id'],view_id='V_FRONT',
                                    target_type='CircularArea',diameter_mm=8.,target_point_mm=[12.,13.,12.],quadrant_hint='Bottom')],
                balloons=[dict(item_no=1,component_name='LEFT_FIXTURE',view_id='V_THICK',quantity=2,part_no='NXD-T2',
                               material='铝合金',quadrant_hint='Right')],
                parts_list=dict(enabled=True,anchor='AboveTitleBlock'),
                general_notes=['ISO 8015；ISO 22081:2021 未注面轮廓度 ⌓ 0.2 | A |，未注线性尺寸公差 ±0.15 mm。'])
    write_json(target,plan)
    return 0


if __name__ == '__main__':
    sys.exit(main())
