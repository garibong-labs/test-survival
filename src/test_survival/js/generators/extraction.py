"""Test code from a model response."""
import re

START, END = '###Test START##', '###Test END##'
FENCE = re.compile(r'```[A-Za-z0-9_+-]*[ \t]*\n(.*?)```', re.S)


def strip_fences(code):
    lines = [line for line in code.strip().splitlines() if not line.strip().startswith('```')]
    return '\n'.join(lines).strip()+'\n'


def extract(text):
    """{'code', 'how'}: the marked test file, else the longest fenced code block."""
    text = text or ''
    start = text.find(START)
    if start >= 0:
        end = text.find(END, start+len(START))
        body = text[start+len(START):end if end >= 0 else len(text)]
        if body.strip():
            return dict(code=strip_fences(body), how='markers' if end >= 0 else 'start-marker-only')
    blocks = FENCE.findall(text)
    if blocks:
        return dict(code=strip_fences(max(blocks, key=len)), how='fenced-block')
    return dict(code=None, how='none')


def code_block(text):
    """The first fenced code block (KTester's code responses), else the longest one."""
    blocks = FENCE.findall(text or '')
    for block in blocks:
        if block.strip():
            return block.strip()+'\n'
    return None


def json_block(text):
    """KTester's case responses: the JSON in a ```json block, else the outermost brackets."""
    import json
    candidates = [b for b in FENCE.findall(text or '')]
    if text:
        first = min([i for i in (text.find('['), text.find('{')) if i >= 0], default=-1)
        if first >= 0:
            candidates.append(text[first:max(text.rfind(']'), text.rfind('}'))+1])
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    return None
