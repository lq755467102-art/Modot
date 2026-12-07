"""Grok Imagine tool registration and image handoff to retained artifacts."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from loop import grok_imagine, imagine_tools, workbench
from loop.tools import Registry


class ImagineToolsTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        self.session = SimpleNamespace(dir=Path('original-conversation'))
        self.provider = object()
        self.connection = grok_imagine.Connection('https://api.x.ai/v1', 'fixture')

    def test_unconfigured_grok_leaves_generation_tools_unavailable(self):
        with patch.object(grok_imagine, 'connection', side_effect=grok_imagine.ImagineError('grok_unconfigured', 'Missing')):
            imagine_tools.install(self.registry, self.session, self.provider)
        self.assertIsNone(self.registry.get('generate_image'))
        self.assertIsNone(self.registry.get('generate_video'))

    def test_image_checks_approval_and_publishes_exact_version(self):
        with patch.object(grok_imagine, 'connection', return_value=self.connection) as connect, \
                patch.object(imagine_tools, 'live_guard') as guard, \
                patch.object(imagine_tools, 'current_call', return_value={'actionId': 'image-action'}), \
                patch.object(imagine_tools.permissions, 'authorize') as authorize, \
                patch.object(grok_imagine, 'generate_image', return_value=(b'image', 'image/png')) as generate, \
                patch.object(imagine_tools.image_evidence, 'decode', return_value=(640, 480)), \
                patch.object(imagine_tools.artifacts, 'publish', return_value={'id': 'artifact', 'version': {'id': 'version', 'bytes': 5}}) as publish:
            imagine_tools.install(self.registry, self.session, self.provider)
            tool = self.registry.get('generate_image')
            authorize.side_effect = workbench.Problem('approval_denied', 'Declined', 403)
            with self.assertRaises(workbench.Problem):
                tool.fn(prompt='Paper boat', title='Example')
            generate.assert_not_called()
            publish.assert_not_called()
            authorize.side_effect = None
            receipt = tool.fn(prompt='Paper boat', title='Example', aspect_ratio='4:3')

        self.assertEqual(connect.call_args.args, (self.connection.identity,))
        self.assertEqual(authorize.call_args.args[0]['prompt'], 'Paper boat')
        self.assertEqual(authorize.call_args.kwargs['validate_live'], guard.return_value)
        self.assertEqual(publish.call_args.args[0], 'original-conversation')
        self.assertEqual(publish.call_args.kwargs['prepared_image'], (b'image', 'image/png', {'width': 640, 'height': 480}))
        self.assertEqual(receipt['markdown'], '![生成图片](retained-output:artifact/version)')


if __name__ == '__main__':
    unittest.main()
