"""Unusable transport observations never become partial classification evidence."""
import hashlib
import io
import inspect
import json
import textwrap
from urllib.error import HTTPError

import pytest

from sentinel.feed import openfigi, provider_budget
from sentinel.feed.alpaca_transport import (
    AlpacaTransportRefused, AlpacaTransportUnavailable, measure_requests,
)


class Reply(io.BytesIO):
    status = 200


@pytest.fixture
def mapping(monkeypatch, tmp_path):
    monkeypatch.setenv('OPENFIGI_API_KEY', 'private-test-key')
    monkeypatch.setenv('SENTINEL_STATE_DIR', str(tmp_path))
    now = [0.0]
    monkeypatch.setattr(provider_budget.time, 'monotonic', lambda: now[0])
    assets = [{'asset_id': value, 'ticker': value, 'name': value, 'exchange': 'NYSE'}
              for value in ('ABC', 'DEF')]
    calls, delays = [], []

    def client(replies):
        replies = iter(replies)

        class Opener:
            def open(self, request, timeout):
                calls.append((request, timeout))
                result = next(replies)
                if isinstance(result, Exception):
                    raise result
                return Reply(result)

        def sleep(delay):
            if delay:
                delays.append(delay)
            now[0] += delay

        return openfigi.Client(opener=Opener(), sleeper=sleep, monotonic=lambda: now[0])

    return assets, calls, delays, now, client


@pytest.mark.parametrize('invalid', [[], [{}], [{}, {}, {}], {'error': 'private-provider-detail'}])
def test_incomplete_response_retries_identical_batch_and_retains_only_complete_evidence(mapping, invalid):
    assets, calls, delays, _, client = mapping
    complete = [{'warning': 'No identifier found.'}] * len(assets)
    accepted = json.dumps(complete).encode()
    rejected = json.dumps(invalid).encode()
    with measure_requests() as metrics:
        values, proof = client([rejected, accepted]).mapping(assets)
    assert values == complete and len(calls) == 2
    assert calls[0][0].data == calls[1][0].data
    assert all(request.full_url == openfigi.ENDPOINT and request.method == 'POST'
               for request, _ in calls)
    assert delays == [1]
    assert proof['sha256'] == hashlib.sha256(accepted).hexdigest()
    assert proof['bytes'] == len(accepted)
    assert 'private-' not in repr(proof)
    assert (metrics.requests, metrics.retries, metrics.response_bytes) == (2, 1, len(rejected) + len(accepted))
    assert {'pacing', 'http', 'decode', 'retry_backoff'} <= metrics.elapsed_ns.keys()


def test_repeated_incomplete_responses_exhaust_four_attempts_without_admission(mapping):
    assets, calls, delays, _, client = mapping
    with measure_requests() as metrics, pytest.raises(AlpacaTransportUnavailable, match='count') as error:
        client([b'[]'] * 4).mapping(assets)
    assert len(calls) == 4 and delays == [1, 2, 4]
    assert (metrics.requests, metrics.retries, metrics.response_bytes) == (4, 3, 8)
    assert len({request.data for request, _ in calls}) == 1
    assert 'private-' not in str(error.value)


def test_original_acquisition_budget_stops_backoff_without_an_extra_request(mapping):
    assets, calls, delays, now, client = mapping
    with provider_budget.budget(seconds=2), pytest.raises(AlpacaTransportUnavailable, match='deadline'):
        client([b'[]'] * 4).mapping(assets)
    assert len(calls) == 2 and delays == [1] and now[0] == 1
    assert [timeout for _, timeout in calls] == [2, 1]


@pytest.mark.parametrize('raw', [b'not-json', b'x' * (2 * 1024 * 1024 + 1)],
                         ids=['invalid-json', 'oversized'])
def test_malformed_or_oversized_body_remains_an_immediate_refusal(mapping, raw):
    assets, calls, delays, _, client = mapping
    with pytest.raises(AlpacaTransportRefused) as error:
        client([raw]).mapping(assets)
    assert type(error.value) is AlpacaTransportRefused
    assert len(calls) == 1 and not delays


def test_permanent_http_refusal_is_not_retried_or_reported_with_private_text(mapping):
    assets, calls, delays, _, client = mapping
    refused = HTTPError(openfigi.ENDPOINT, 400, 'private-provider-detail', {}, None)
    with pytest.raises(AlpacaTransportRefused, match='HTTP 400') as error:
        client([refused]).mapping(assets)
    assert type(error.value) is AlpacaTransportRefused
    assert len(calls) == 1 and not delays and 'private-' not in str(error.value)


def test_full_width_never_bypasses_independent_classification_shape(mapping):
    assets, calls, _, _, client = mapping
    values, _ = client([b'[{}, {}]']).mapping(assets)
    with pytest.raises(AlpacaTransportRefused, match='coverage'):
        openfigi.classify(assets[0], values[0])
    assert len(calls) == 1


@pytest.mark.parametrize('original,replacement,expected', [
    ('if not isinstance(values, list) or len(values) != len(assets):', 'if False:', AssertionError),
    ('if attempt == 3:', 'if True:', AlpacaTransportUnavailable),
    ('metrics.requests += 1', 'pass', AssertionError),
], ids=['cardinality-guard', 'retry', 'request-metric'])
def test_omission_falsifiers_break_the_recovery_oracle(mapping, monkeypatch, original, replacement, expected):
    source = textwrap.dedent(inspect.getsource(openfigi.Client.mapping))
    assert source.count(original) == 1
    scope = dict(openfigi.__dict__)
    exec(source.replace(original, replacement), scope)
    monkeypatch.setattr(openfigi.Client, 'mapping', scope['mapping'])
    with pytest.raises(expected):
        test_incomplete_response_retries_identical_batch_and_retains_only_complete_evidence(mapping, [])
