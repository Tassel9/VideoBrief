# tests/test_unified_output.py
import pytest
from mcp.error_codes import ErrorCode, ErrorInfo
from mcp.unified_output import UnifiedToolOutput, OutputStatus, OutputMeta, _result_count


class TestErrorInfo:
    def test_error_info_basic(self):
        ei = ErrorInfo(ErrorCode.TIMEOUT, 'timeout', retryable=True)
        assert ei.type == ErrorCode.TIMEOUT
        assert ei.retryable is True

    def test_error_info_with_details(self):
        ei = ErrorInfo(ErrorCode.MISSING_REQUIRED_PARAM, 'missing', details={'missing': ['query']})
        assert ei.details == {'missing': ['query']}

    def test_error_info_to_dict(self):
        ei = ErrorInfo(ErrorCode.RESOURCE_NOT_FOUND, 'not found')
        d = ei.to_dict()
        assert d['type'] == 'RESOURCE_NOT_FOUND'
        assert d['retryable'] is False

    def test_error_info_retryable_default(self):
        ei = ErrorInfo(ErrorCode.INTERNAL_ERROR, 'err')
        assert ei.retryable is False


class TestOutputMeta:
    def test_defaults(self):
        meta = OutputMeta()
        assert meta.tool_name == ''
        assert meta.cached is False

    def test_to_dict(self):
        meta = OutputMeta(tool_name='test', latency_ms=100.5, cached=True)
        d = meta.to_dict()
        assert d['tool_name'] == 'test'


class TestUnifiedToolOutput:
    def test_success_factory(self):
        output = UnifiedToolOutput.of_success(data={'key': 'value'}, tool_name='t', latency_ms=50.0)
        assert output.status == OutputStatus.SUCCESS
        assert output.data == {'key': 'value'}
        assert output.error is None

    def test_success_list_data(self):
        output = UnifiedToolOutput.of_success(data=[1, 2, 3])
        assert output.meta.result_count == 3

    def test_success_dict_with_files(self):
        output = UnifiedToolOutput.of_success(data={'files': [{'a': 1}, {'b': 2}]})
        assert output.meta.result_count == 2

    def test_error_factory(self):
        ei = ErrorInfo(ErrorCode.TIMEOUT, 'timeout', retryable=True)
        output = UnifiedToolOutput.of_error(ei, tool_name='slow')
        assert output.status == OutputStatus.ERROR
        assert output.error.type == ErrorCode.TIMEOUT

    def test_empty_factory(self):
        output = UnifiedToolOutput.of_empty(message='no results')
        assert output.status == OutputStatus.EMPTY
        assert output.data == {'message': 'no results', 'items': []}

    def test_partial_factory(self):
        output = UnifiedToolOutput.of_partial(data=['a', 'b'], reason='truncated', tool_name='r')
        assert output.status == OutputStatus.PARTIAL
        assert output.error.type == ErrorCode.CONTENT_TRUNCATED
        assert output.meta.truncated is True

    def test_partial_no_reason(self):
        output = UnifiedToolOutput.of_partial(data=[1], reason='')
        assert output.error is None

    def test_to_dict_success(self):
        output = UnifiedToolOutput.of_success(data={'x': 1}, tool_name='t')
        d = output.to_dict()
        assert d['status'] == 'success'
        assert 'error' not in d

    def test_to_dict_error(self):
        ei = ErrorInfo(ErrorCode.PERMISSION_DENIED, 'denied')
        output = UnifiedToolOutput.of_error(ei, tool_name='t')
        d = output.to_dict()
        assert d['status'] == 'error'
        assert d['error']['type'] == 'PERMISSION_DENIED'


class TestResultCount:
    def test_list(self): assert _result_count([1, 2, 3]) == 3
    def test_empty_list(self): assert _result_count([]) == 0
    def test_dict_with_files(self): assert _result_count({'files': [1, 2]}) == 2
    def test_dict_with_items(self): assert _result_count({'items': [1]}) == 1
    def test_dict_with_results(self): assert _result_count({'results': [1, 2, 3, 4]}) == 4
    def test_plain_dict(self): assert _result_count({'a': 1}) == 1
    def test_none(self): assert _result_count(None) == 0
    def test_string(self): assert _result_count('hello') == 1
