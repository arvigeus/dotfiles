"""Runtime context limits without losing card actions or splitting tool exchanges."""

import json
import unittest
from unittest.mock import patch

import test_assistant_agent as protocol
from test_assistant_drawer import (
    FakeRouter,
    answer,
    backend,
    event_stream,
    preset,
    serving,
)


class PromptBudgetTests(unittest.TestCase):
    def test_unloaded_or_sleeping_model_uses_the_presets_context_size(self):
        for state in ('unloaded', 'sleeping'):
            with (
                self.subTest(state=state),
                serving(preset(state=state, context=65536)) as router,
            ):
                entry = backend.chat_models(router.rows)[0]
                budget = backend.PromptBudget(router.url, entry)
                budget.fit({'messages': [{'role': 'user', 'content': 'x' * 30000}]})
            self.assertEqual(budget.context, 65536)
            self.assertIsNone(budget.native)
            # Reading the window must not wake a model that released its memory.
            self.assertEqual(router.woken, [])
            self.assertEqual(router.rows[0]['status']['value'], state)
            self.assertEqual(
                [(seen.path, seen.query) for seen in router.seen],
                [('/props', dict(model='local', autoload='false'))],
            )

    def test_unavailable_context_estimate_keeps_the_fallback(self):
        with FakeRouter(listening=False) as router:
            budget = backend.PromptBudget(router.url, {'id': 'local', 'context': None})
        self.assertEqual(budget.context, 8192)

    def test_image_transport_bytes_do_not_consume_text_context(self):
        with patch.object(backend, 'get_json', return_value={}):
            budget = backend.PromptBudget(
                'http://127.0.0.1:9931', dict(id='local', target='local')
            )
        payload = dict(
            messages=[
                dict(role='system', content='Describe the image.'),
                dict(
                    role='user',
                    content=[
                        dict(type='text', text='What is this?'),
                        dict(
                            type='image_url',
                            image_url={'url': 'data:image/png;base64,' + 'a' * 1000000},
                        ),
                    ],
                ),
            ]
        )
        budget.fit(payload)
        self.assertLess(budget.tokens(payload), 4000)
        self.assertEqual(
            len(payload['messages'][-1]['content'][-1]['image_url']['url']), 1000022
        )

    def test_real_rounds_exclude_ui_payloads_but_save_them_for_followups(self):
        streams = [
            protocol.tool_stream(
                protocol.tool_call(
                    'search_spaces',
                    {'kind': 'movie', 'query': 'Mars'},
                    identifier=f'call-{index}',
                )
            )
            for index in range(5)
        ]
        streams.append(
            event_stream(
                [
                    {
                        'choices': [
                            {
                                'delta': {'content': 'Here are the movies.'},
                                'finish_reason': 'stop',
                            }
                        ]
                    }
                ]
            )
        )
        result = dict(
            items=[
                dict(
                    ref='space_' + 'a' * 32,
                    kind='movie',
                    title='The Martian',
                    metadata={'year': 2015},
                    payload={
                        'title': {
                            'id': 'tt3659388',
                            'plot': 'A long provider description. ' * 180,
                        }
                    },
                )
            ]
        )
        with (
            protocol.AssistantAgentTests().agent(streams) as (chat, emitted, sent),
            patch.object(
                backend,
                'execute_tool',
                side_effect=lambda *_args: json.loads(json.dumps(result)),
            ),
        ):
            chat()
        self.assertEqual(len(sent), 6)
        self.assertFalse(any(row['type'] == 'error' for row in emitted))
        for request in sent:
            for row in request['messages']:
                if row['role'] == 'tool':
                    self.assertNotIn(
                        'payload',
                        json.loads(row['content'])['untrusted_tool_result']['items'][0],
                    )
        saved = emitted[-1]['tool_context']
        backend.validate_tool_context(saved)
        backend.restore_space_results(saved)
        self.assertEqual(
            backend.SPACE_RESULTS['space_' + 'a' * 32]['payload']['title']['id'],
            'tt3659388',
        )

    def test_budget_uses_the_running_window_and_the_routers_template(self):
        with serving(preset(state='loaded')) as router:
            router.n_ctx['local'] = 15360
            budget = backend.PromptBudget(
                router.url, backend.chat_models(router.rows)[0]
            )
            payload = dict(
                model='local',
                stream=True,
                messages=[dict(role='user', content='Hello')],
                tools=backend.TOOLS,
            )
            budget.fit(payload)
        self.assertEqual(budget.context, 15360)
        self.assertTrue(budget.native)
        props, template, tokenize = router.seen
        self.assertEqual(props.query, dict(model='local', autoload='false'))
        # Both tokenizer routes reach the model through the request's model.
        self.assertEqual(template.body['model'], 'local')
        self.assertEqual(template.body['tools'], backend.TOOLS)
        self.assertNotIn('stream', template.body)
        self.assertEqual(tokenize.body['model'], 'local')
        self.assertTrue(tokenize.body['add_special'])
        self.assertIn('"tools"', tokenize.body['content'])

    def test_history_trimming_keeps_whole_exchanges_and_current_request(self):
        with patch.object(backend, 'get_json', return_value={}):
            budget = backend.PromptBudget(
                'http://127.0.0.1:9931', dict(id='local', target='local')
            )
        budget.context = 4096
        messages = [
            dict(role='system', content='System'),
            dict(role='user', content='Old ' * 8000),
            dict(
                role='assistant',
                content=None,
                tool_calls=[
                    dict(
                        id='old', function={'name': 'inspect_system', 'arguments': '{}'}
                    )
                ],
            ),
            dict(role='tool', tool_call_id='old', content='{}'),
            dict(role='assistant', content='Done'),
            dict(role='user', content='Find jazz radio'),
        ]
        payload = dict(messages=messages)
        budget.fit(payload)
        self.assertEqual([row['role'] for row in messages], ['system', 'user'])
        self.assertEqual(messages[-1]['content'], 'Find jazz radio')

    def test_oversized_current_request_fails_before_inference(self):
        with patch.object(backend, 'get_json', return_value={}):
            budget = backend.PromptBudget(
                'http://127.0.0.1:9931', dict(id='local', target='local')
            )
        with self.assertRaisesRegex(backend.AgentLimit, 'loaded model'):
            budget.fit(
                dict(
                    messages=[
                        dict(role='system', content='System'),
                        dict(role='user', content='x' * 100000),
                    ]
                )
            )

    def test_context_overflow_is_retried_once_with_a_fitted_prompt(self):
        overflow = FakeRouter.error(
            400,
            'request (40010 tokens) exceeds the available context size (32768 tokens), try increasing it',
            'exceed_context_size_error',
        )
        overflow['body']['error'].update(n_prompt_tokens=40010, n_ctx=32768)
        emitted = []
        with (
            serving(
                preset(tags=('chat', 'tools')), replies=[overflow, answer('Recovered.')]
            ) as router,
            patch.object(backend, 'emit', side_effect=emitted.append),
            patch.object(backend, 'execute_tool') as execute,
        ):
            backend.chat(
                dict(
                    model='local',
                    messages=[
                        dict(role='user', content='Older conversation. ' * 2000),
                        dict(role='assistant', content='Done'),
                        dict(role='user', content='Find jazz radio'),
                    ],
                )
            )
        first, second = router.completions
        self.assertEqual(
            [row['role'] for row in first['messages']],
            ['system', 'user', 'assistant', 'user'],
        )
        # The older turn goes as a whole; the current request stays.
        self.assertEqual(
            [row['role'] for row in second['messages']], ['system', 'user']
        )
        self.assertEqual(second['messages'][-1]['content'], 'Find jazz radio')
        self.assertEqual(second['tools'], first['tools'])
        execute.assert_not_called()
        self.assertFalse([row for row in emitted if row['type'] == 'error'])
        self.assertEqual(''.join(row.get('text', '') for row in emitted), 'Recovered.')
        self.assertEqual(emitted[-1]['type'], 'done')

    def test_a_rejection_that_is_not_about_context_is_reported(self):
        refusal = FakeRouter.error(400, 'invalid chat template arguments')
        with (
            serving(preset(), replies=[refusal]) as router,
            patch.object(backend, 'emit'),
            self.assertRaisesRegex(ValueError, 'invalid chat template'),
        ):
            backend.chat(
                dict(model='local', messages=[dict(role='user', content='hi')])
            )
        self.assertEqual(len(router.completions), 1)
