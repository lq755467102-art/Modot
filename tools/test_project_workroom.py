"""Project/worktree binding against actual registry and directories; no model calls."""
import json
import stat
from pathlib import Path
import unittest
from unittest.mock import patch
from tools.test_conversations import ConversationFixture
from loop import project_workroom as R, projects, workbench as W


class ProjectWorkroomTests(ConversationFixture, unittest.TestCase):
    def setup_project(self):
        code = self.root / 'project-code'
        code.mkdir()
        (code / 'api.py').write_text('USER_CONTENT = 1\n', encoding='utf8')
        _, owner = projects.route('POST', ['projects'], {'name': 'workroom-project'})
        _, resource = projects.route('POST', ['projects', owner['id'], 'resources'], {'path': str(code), 'kind': 'code'})
        projects.route('POST', ['projects', owner['id'], 'resources', resource['id'], 'permission'],
                       {'permission': 'read', 'confirm': True})
        _, thread = self.call('POST')
        projects.set_scope(thread['id'], {'projectId': owner['id'], 'resourceIds': [resource['id']]}, self.sv)
        return code, owner, resource, thread

    def open(self, thread, root=None, revision=None):
        view = R.context(thread['id'])
        return R.open_root(dict(conversationId=thread['id'], resourceId=root or view['roots'][0]['resourceId'],
                                scopeRevision=revision or view['scopeRevision']))

    def test_metadata_resolution_never_runs_git_copies_or_registers(self):
        _, owner, resource, thread = self.setup_project()
        before = W.registry()
        with patch.object(W, 'safe_git', side_effect=AssertionError('metadata must not run Git')), \
             patch.object(W, 'register', side_effect=AssertionError('GET must not register')):
            status, view = R.route('GET', [], {'conversationId': [thread['id']]}, {})
        self.assertEqual(status, 200)
        self.assertEqual(view['project']['id'], owner['id'])
        self.assertEqual([r['resourceId'] for r in view['roots']], [resource['id']])
        self.assertEqual(before, W.registry())

    def test_two_conversations_reuse_real_root_without_grant_or_source_changes(self):
        code, owner, resource, thread = self.setup_project()
        _, other = self.call('POST')
        projects.set_scope(other['id'], {'projectId': owner['id'], 'resourceIds': [resource['id']]}, self.sv)
        before = (code / 'api.py').read_bytes()
        with patch.object(W, 'safe_git', side_effect=AssertionError('open must not run Git')):
            first, second = self.open(thread), self.open(other)
        self.assertEqual(first['workspaceId'], second['workspaceId'])
        self.assertEqual(W.workspace(first['workspaceId'])['path'], str(code))
        self.assertEqual((code / 'api.py').read_bytes(), before)
        saved = projects.project(owner['id'])['resources'][resource['id']]
        self.assertFalse(saved.get('write', False))
        self.assertFalse(saved.get('execute', False))

    def test_scope_change_and_revocation_reject_old_open_before_registration(self):
        _, owner, resource, thread = self.setup_project()
        old = R.context(thread['id'])
        projects.route('POST', ['projects', owner['id'], 'resources', resource['id'], 'permission'], {'permission': 'none'})
        with patch.object(W, 'register', side_effect=AssertionError('revoked root was registered')):
            with self.assertRaises(W.Problem) as caught:
                self.open(thread, resource['id'], old['scopeRevision'])
        self.assertEqual(caught.exception.code, 'workroom_changed')
        self.assertEqual(R.context(thread['id'])['roots'], [])

    def test_active_worktree_is_the_root_and_switch_back_restores_original(self):
        code, owner, resource, thread = self.setup_project()
        checkout = self.root / 'checkout'
        checkout.mkdir()
        (checkout / 'tree-only.py').write_text('VALUE = 2\n')
        binding = dict(id='tree-resource', projectId=owner['id'], sourcePath=str(code), path=str(checkout), active=True, used=True)
        W.change_registry(lambda data: data['threads'][thread['id']].update(codeWorktrees={resource['id']: binding}))
        view = R.context(thread['id'])
        self.assertEqual(view['roots'][0]['path'], str(checkout))
        self.assertEqual(view['roots'][0]['checkout'], 'worktree')
        self.assertEqual(self.open(thread)['path'], str(checkout))
        W.change_registry(lambda data: data['threads'][thread['id']]['codeWorktrees'][resource['id']].update(active=False))
        self.assertEqual(self.open(thread)['path'], str(code))
        self.assertFalse((code / 'tree-only.py').exists())

    def test_unselected_and_readonly_review_roots_cannot_be_opened(self):
        _, owner, resource, thread = self.setup_project()
        extra = self.root / 'unselected'
        extra.mkdir()
        _, other = projects.route('POST', ['projects', owner['id'], 'resources'], {'path': str(extra), 'kind': 'code'})
        projects.route('POST', ['projects', owner['id'], 'resources', other['id'], 'permission'], {'permission': 'read', 'confirm': True})
        with self.assertRaises(W.Problem) as caught:
            self.open(thread, other['id'])
        self.assertEqual(caught.exception.code, 'resource_denied')
        W.change_registry(lambda data: data['threads'][thread['id']].update(readonlyEvidence=True))
        with self.assertRaises(W.Problem) as caught:
            self.open(thread, resource['id'])
        self.assertEqual(caught.exception.code, 'readonly_evidence')

    def test_no_project_invalid_scope_and_moved_directory_never_fall_back(self):
        self.assertEqual(R.context()['status'], 'no_project')
        with self.assertRaises(W.Problem): R.context(['bad'])
        code, owner, resource, thread = self.setup_project()
        with self.assertRaises(W.Problem): R.context(thread['id'], owner['id'])
        W.change_registry(lambda data: data['projects'][owner['id']]['resources'][resource['id']].update(path=str(self.root / 'missing')))
        with self.assertRaises(W.Problem) as caught: self.open(thread)
        self.assertEqual(caught.exception.code, 'resource_moved')
        self.assertEqual((code / 'api.py').read_text(), 'USER_CONTENT = 1\n')

    def test_linked_file_modes_require_a_real_file_in_the_current_scope(self):
        code, owner, resource, thread = self.setup_project()
        outside = self.root / 'outside.py'
        outside.write_text('OUTSIDE\n', encoding='utf8')
        video = code / 'footage.mp4'
        video.write_bytes(b'\x00\x00\x00\x18ftypmp42')
        large = code / 'large.txt'
        large.write_text('a' * (W.LIMIT + 1), encoding='utf8')
        readonly = code / 'read-only.md'
        readonly.write_text('Read only\n', encoding='utf8')
        readonly.chmod(stat.S_IREAD)
        self.addCleanup(readonly.chmod, stat.S_IREAD | stat.S_IWRITE)
        before = W.registry()

        def target(path):
            status, reply = R.route('GET', ['linked-file'], {'conversationId': [thread['id']], 'path': [str(path)]}, {})
            self.assertEqual(status, 200)
            self.assertEqual(reply['resourceId'], resource['id'])
            self.assertEqual(reply['scopeRevision'], R.context(thread['id'])['scopeRevision'])
            return reply

        editable = target(code / 'api.py')
        self.assertEqual(editable['mode'], 'edit')
        self.assertEqual(editable['path'], 'api.py')
        self.assertEqual(editable['revision'], target('./api.py')['revision'])
        self.assertEqual(target(large)['mode'], 'readonly')
        self.assertEqual(target(readonly)['mode'], 'readonly')
        self.assertEqual((target(video)['mode'], target(video)['mimeType']), ('binary', 'video/mp4'))
        for path in (outside, '../outside.py', '.git/HEAD', 'missing.md', 'api.py:stream'):
            with self.subTest(path=path):
                with self.assertRaises(W.Problem):
                    target(path)
        self.assertEqual(W.registry(), before)
        projects.route('POST', ['projects', owner['id'], 'resources', resource['id'], 'permission'], {'permission': 'none'})
        with self.assertRaises(W.Problem):
            target(code / 'api.py')

    def test_linked_file_content_keeps_its_checkout_and_rechecks_scope(self):
        code, owner, resource, thread = self.setup_project()
        other = self.root / 'another-code'
        other.mkdir()
        (other / 'api.py').write_text('OTHER_CHECKOUT\n', encoding='utf8')
        _, second = projects.route('POST', ['projects', owner['id'], 'resources'], {'path': str(other), 'kind': 'code'})
        projects.route('POST', ['projects', owner['id'], 'resources', second['id'], 'permission'],
                       {'permission': 'read', 'confirm': True})
        projects.set_scope(thread['id'], {'projectId': owner['id'], 'resourceIds': [resource['id'], second['id']]}, self.sv)
        with self.assertRaises(W.Problem) as ambiguous:
            R.linked_file(thread['id'], 'api.py')
        self.assertEqual(ambiguous.exception.code, 'ambiguous_file_link')
        chosen = R.linked_file(thread['id'], str(code / 'api.py'))
        self.assertFalse(chosen['defaultOpen'])
        self.assertEqual(Path(chosen['absolutePath']), code / 'api.py')
        bound = [thread['id'], chosen['path'], chosen['resourceId'], chosen['scopeRevision']]
        self.assertEqual(R.linked_file(*bound)['absolutePath'], chosen['absolutePath'])
        self.assertEqual(R.linked_file_content(*bound, chosen['absolutePath'])['text'], (code / 'api.py').read_bytes().decode('utf8'))
        with self.assertRaises(W.Problem) as moved:
            R.linked_file_content(*bound, str(other / 'api.py'))
        self.assertEqual(moved.exception.code, 'workroom_changed')
        projects.set_scope(thread['id'], {'projectId': owner['id'], 'resourceIds': [second['id']]}, self.sv)
        with self.assertRaises(W.Problem) as revoked:
            R.linked_file_content(*bound, chosen['absolutePath'])
        self.assertEqual(revoked.exception.code, 'workroom_changed')


if __name__ == '__main__': unittest.main(verbosity=2)
