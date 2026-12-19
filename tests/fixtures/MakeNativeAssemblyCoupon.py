"""Create an NX 12 assembly with two independently positioned occurrences of the same part."""

import os
import sys

import NXOpen

sys.path.insert(0,os.environ["NXDRAW_HANDOFF_SCRIPTS"])
from job_files import read_json, sha256, write_json
from nx_views import close_part, save_part


def main():
    job = read_json(os.environ["NXDRAW_HANDOFF_JOB"])
    source = job["master_part_path"]
    before = sha256(source)
    result = os.environ["NXDRAW_HANDOFF_OUT"]
    path = os.path.join(os.path.dirname(result),"native_assembly.prt")
    if os.path.exists(path):
        raise FileExistsError(path)
    session = NXOpen.Session.GetSession()
    assembly = session.Parts.NewDisplay(path,NXOpen.Part.Units.Millimeters)
    rotation = NXOpen.Matrix3x3()
    rotation.Xx = rotation.Yy = rotation.Zz = 1.
    occurrences = []
    for x, name in ((0.,"LEFT_FIXTURE"),(80.,"RIGHT_FIXTURE")):
        component,status = assembly.ComponentAssembly.AddComponent(source,"MODEL",name,NXOpen.Point3d(x,0.,0.),rotation,-1)
        try:
            if status.NumberUnloadedParts:
                raise ValueError("Could not load the source fixture")
        finally:
            status.Dispose()
        occurrences.append(component)
    reference = next((ref for ref in assembly.GetAllReferenceSets() if ref.Name == "MODEL"), None)
    if reference is None:
        reference = assembly.CreateReferenceSet()
        reference.SetName("MODEL")
    included = {member.Tag for member in reference.AskAllDirectMembers()}
    remaining = [component for component in occurrences if component.Tag not in included]
    if remaining:
        reference.AddObjectsToReferenceSet(remaining)
    for key,value in [("DB_PART_NO","NXD-T3"),("DB_PART_NAME","原生装配标注样件"),
                      ("MATERIALS","组合件"),("WEIGHT","0.154")]:
        assembly.SetUserAttribute(key,-1,value,NXOpen.Update.Option.Now)
    save_part(assembly)
    close_part(assembly)
    if sha256(source) != before:
        raise ValueError("Fixture master changed")
    write_json(result,dict(status="OK",master=path))


if __name__ == "__main__":
    main()
