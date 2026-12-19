"""Cold readback, spoofed drafting-line rejection, and independent FCF stack exercise."""
import os
import sys
import traceback

import NXOpen
import NXOpen.UF

sys.path.insert(0, os.environ['NXDRAW_HANDOFF_SCRIPTS'])
from job_files import read_json, sha256, write_json
from nx_annotations import (_create_secondary_fcf, _frame, _symbol_builder, _bind_origin_to_dimension,
                            _text_box, reconcile_annotations)
from nx_compat import editing, item_id, native_commit, tag_item, VerificationError
from nx_title import check_title, title_cells
from nx_views import check_master, close_part, open_part, reconcile_views, save_part, update
from nx_supplemental import reconcile_supplemental


def frames(part, uf):
    spec = dict(symbol='Flatness', tolerance_value=.1, diameter_zone=False, zone_modifier='NONE',
                combined_zone=False, datums=[])
    with editing(_symbol_builder(part,'fcf',None)) as b:
        _frame(b,part,spec,True)
        b.Origin.OriginPoint = NXOpen.Point3d(306.,160.,0.)
        first = native_commit(b)
    tag_item(first,'G_90')
    dim = next(obj for obj in part.Dimensions if item_id(obj)=='D_06')
    origin = dim.AnnotationOrigin
    _bind_origin_to_dimension(uf,first,dim,(origin.X,origin.Y-8.))
    second_spec = dict(spec, tolerance_value=.05)
    second = _create_secondary_fcf(part,uf,first,second_spec,'G_90')
    return first, second, spec, second_spec


def main():
    path = os.environ['NXDRAW_HANDOFF_OUT']
    job = read_json(os.environ['NXDRAW_HANDOFF_JOB'])
    r = {'status':'ERROR'}
    stage = job.get('probe', 'readback')
    session = NXOpen.Session.GetSession()
    uf = NXOpen.UF.UFSession.GetUFSession()
    tracked = [job[key] for key in ('master_part_path','template_file','output_dwg_path') if key in job]
    before = {f:sha256(f) for f in tracked}
    try:
        part = open_part(session, job['output_dwg_path'])
        if stage == 'stack_reopen':
            reads = {}
            list(part.DrawingSheets)[0].Open()
            for obj in part.Gdts:
                key = item_id(obj)
                if key in ('G_90','G_90__2'):
                    origin,_ = uf.Drf.AskAssociativeOrigin(obj.Tag)
                    with editing(_symbol_builder(part,'fcf',obj)) as b:
                        spec = dict(symbol='Flatness',tolerance_value=.05 if key.endswith('__2') else .1,
                                    diameter_zone=False,zone_modifier='NONE',combined_zone=False,datums=[])
                        native = _frame(b,part,spec,False)
                    reads[key] = {'retained':bool(obj.IsRetained), 'origin_type':str(origin.OriginType),
                                  'tag':obj.Tag,'stack_parent':origin.StackAnnotation,
                                  'bounds':_text_box(uf,obj).to_dict(),'native_frame':native}
            r['frames'] = reads
            if len(reads) != 2 or any(record['retained'] for record in reads.values()):
                raise ValueError('Independent FCF stack was not preserved')
            if reads['G_90__2']['stack_parent'] != reads['G_90']['tag']:
                raise ValueError('Secondary FCF no longer follows the primary stack')
            close_part(part)
        elif stage == 'tree_stack':
            clone = os.path.splitext(path)[0]+'.prt'
            assert not os.path.exists(clone)
            status = part.SaveAs(clone)
            if status:
                status.Dispose()
            list(part.DrawingSheets)[0].Open()
            first, second, _, _ = frames(part,uf)
            update(session,'Persist FCF stack probe')
            save_part(part)
            r['candidate'] = clone
            origin,_ = uf.Drf.AskAssociativeOrigin(second.Tag)
            r.update(stack_origin=str(origin.OriginType), first_tag=first.Tag, parent_tag=origin.OffsetAnnotation)
            close_part(part)
        else:
            plan = read_json(job['plan_path'])
            context = read_json(job['context_path'])
            previous = read_json(job['report_path'])
            r.update(baseline=check_master(part,job['master_part_path'],
                                          allow_entire_part=plan.get('template_kind')=='A3_ASM_58'))
            views = reconcile_views(part,plan,context,plan['sheet_layout'],r)
            if stage == 'raw_negative':
                # Create an intentionally invalid, unsaved construction as a gate test.
                list(part.DrawingSheets)[0].Open()
                mark = session.SetUndoMark(NXOpen.Session.MarkVisibility.Invisible,'Inject raw line')
                try:
                    fake = part.Curves.CreateLine(NXOpen.Point3d(31.,100.,0.),NXOpen.Point3d(35.,95.,0.))
                    tag_item(fake,'D_99_R1')
                    reconcile_annotations(part,views,plan,context,previous)
                except VerificationError as exc:
                    if 'Illegal raw 2D curve' not in str(exc):
                        raise
                    r['blocked'] = str(exc)
                else:
                    raise ValueError('Raw curve escaped annotation gate')
                finally:
                    session.UndoToMark(mark,None)
            else:
                extra = reconcile_supplemental(part,plan,views,context,previous)
                items = reconcile_annotations(part,views,plan,context,previous,extra)
                r['verified'] = {k:v for k,v in items.items() if v['status']=='verified'}
                r['title'] = check_title(part, title_cells(part),context,plan)
            close_part(part)
        r['status'] = 'OK'
    except Exception:
        r['traceback'] = traceback.format_exc()
    finally:
        r['sha256_unchanged'] = before == {f:sha256(f) for f in tracked}
        write_json(path,r)
    if r['status'] != 'OK' or not r['sha256_unchanged']:
        raise RuntimeError('Native annotation fixture verification failed. See ' + path)


if __name__ == '__main__':
    main()
