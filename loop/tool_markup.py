"""Remove serialized DeepSeek tool envelopes from assistant prose without interpreting them."""
import re


_TOKENS = {}
for bar in ('｜', '|'):
    for count in (1, 2):
        marker = bar * count + 'DSML' + bar * count
        _TOKENS['<' + marker] = ('tag', 1)
        _TOKENS['</' + marker] = ('tag', -1)
    for name in ('tool▁calls', 'tool▁call'):
        for word, delta in [('begin', 1), ('end', -1)]:
            _TOKENS[f'<{bar}{name}▁{word}{bar}>'] = ('token', delta)
    _TOKENS[f'<{bar}tool▁sep{bar}>'] = ('token', 0)
_START = re.compile('|'.join(map(re.escape, _TOKENS)))
_PREFIXES = {token[:i] for token in _TOKENS for i in range(1, len(token))}
_LONGEST = max(map(len, _TOKENS))


class ToolTextFilter:
    """Keep only a possible delimiter between deltas. Tag arguments may be arbitrarily long."""
    def __init__(self):
        self.tail = ''
        self.depth = 0
        self.header = 0
        self.slash = False

    def feed(self, chunk):
        data, self.tail = self.tail + chunk, ''
        output = []
        pos = 0
        while pos < len(data):
            if self.header:
                end = data.find('>', pos)
                if end < 0:
                    self.slash = data.endswith('/')
                    break
                self_closing = (data[end-1] == '/' if end > pos else self.slash)
                if not self_closing:
                    self.depth = max(0, self.depth + self.header)
                self.header, self.slash, pos = 0, False, end + 1
                continue
            match = _START.search(data, pos)
            if not match:
                last = data.rfind('<', max(pos, len(data) - _LONGEST))
                end = len(data)
                if last >= 0 and data[last:] in _PREFIXES:
                    self.tail, end = data[last:], last
                if not self.depth:
                    output.append(data[pos:end])
                break
            if not self.depth:
                output.append(data[pos:match.start()])
            kind, delta = _TOKENS[match[0]]
            if kind == 'tag':
                self.header = delta
            else:
                self.depth = max(0, self.depth + delta)
            pos = match.end()
        return ''.join(output)

    def finish(self):
        return '' if self.depth or self.header or 'DSML' in self.tail or 'tool▁' in self.tail else self.tail


def public_text(text):
    if not isinstance(text, str) or ('DSML' not in text and 'tool▁' not in text):
        return text
    stream = ToolTextFilter()
    return stream.feed(text) + stream.finish()
