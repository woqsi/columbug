import qa_helper

STARTS = []


def snapshot(sandbox):
    if not STARTS:
        STARTS.append(1)
        qa_helper.GEN += 1
    return {'gen': qa_helper.GEN, 'own': len(STARTS), 'blob': b'\x00\xff', 'files': sorted(p.name for p in sandbox.iterdir())}
