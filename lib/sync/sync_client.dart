import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/models.dart';
import '../data/debug_log.dart';

/// GitHub Gist 推送地址形态：https://api.github.com/gists/{gist_id}?access_token={PAT}
/// GitHub 已弃用 query 里的 access_token（会 400），这里拆出来改成
/// Authorization 头再请求；返回 (去掉 token 的 URL, 请求头)。
({String url, Map<String, String> headers}) _gistRequest(String url) {
  final uri = Uri.parse(url);
  final token = uri.queryParameters['access_token'];
  final headers = <String, String>{'User-Agent': 'afu-scale'};
  if (token != null && token.isNotEmpty) {
    headers['Authorization'] = 'token $token';
  }
  return (url: uri.replace(query: '').toString(), headers: headers);
}

bool _isGistUrl(String url) => url.contains('api.github.com/gists/');

/// Gist 文档文件名：整存整取的 JSON 文档 {records:[...]}
const _kGistFileName = 'records.json';

/// 记录列表 → Gist 文档内容字符串
String _gistDocContent(List<MeasurementRecord> records) =>
    jsonEncode({'records': records.map((r) => r.toJson()).toList()});

/// Gist 文档内容字符串 → 记录列表（坏内容返回空列表，不抛）
void _logWarn(String message) => DebugLog.instance.log(message, level: 'warn');
List<MeasurementRecord> _parseGistDoc(String content) {
  try {
    final decoded = jsonDecode(content);
    if (decoded is Map<String, dynamic>) {
      final list = decoded['records'];
      if (list is List) {
        return list
            .whereType<Map<String, dynamic>>()
            .map(MeasurementRecord.fromJson)
            .whereType<MeasurementRecord>()
            .toList();
      }
    }
  } catch (e) {
    _logWarn('Gist doc parse failed: $e');
  }
  return const [];
}

/// 推送记录：Gist 模式读-合并-写（按 id 合并、整存整取）；
/// 其余模式 POST {records:[...]}（EdgeOne 等契约一致的服务端）。
/// 返回服务端已接受或已持有的条数；失败返回 0。
Future<int> pushRecords(List<MeasurementRecord> records, String url) async {
  if (records.isEmpty) return 0;
  if (_isGistUrl(url)) return _pushToGist(records, url);
  try {
    final response = await http
        .post(
          Uri.parse(url),
          headers: {'Content-Type': 'application/json'},
          body: jsonEncode({'records': records.map((r) => r.toJson()).toList()}),
        );
    if (response.statusCode < 200 || response.statusCode >= 300) {
      _logWarn('Sync POST failed ${response.statusCode}: ${response.body}');
      return 0;
    }
    final data = _tryDecodeObject(response.body);
    return (data?['received'] as num?)?.toInt() ?? records.length;
  } catch (e) {
    _logWarn('Sync POST error: $e');
    return 0;
  }
}

/// Gist 推送：GET 现有文档 → 按 id 合并（已持有的保留，新记录追加）→ PATCH 写回。
/// received 按契约 = 本批记录全部已接受或已持有的条数。
Future<int> _pushToGist(List<MeasurementRecord> records, String url) async {
  try {
    // 1) 读现有文档（首次推送时文件可能不存在，视为空）
    List<MeasurementRecord> existing = const [];
    final req = _gistRequest(url);
    final getResp = await http.get(Uri.parse(req.url), headers: req.headers);
    if (getResp.statusCode >= 200 && getResp.statusCode < 300) {
      final gist = _tryDecodeObject(getResp.body);
      final file = gist?['files']?[_kGistFileName];
      if (file is Map<String, dynamic> && file['content'] is String) {
        existing = _parseGistDoc(file['content'] as String);
      }
    } else {
      _logWarn('Gist GET failed ${getResp.statusCode}: ${getResp.body}');
      return 0;
    }
    // 2) 按 id 合并
    final byId = <String, MeasurementRecord>{for (final r in existing) r.id: r};
    for (final r in records) {
      byId.putIfAbsent(r.id, () => r);
    }
    // 3) 整存整取写回
    final merged = byId.values.toList();
    final patchResp = await http
        .patch(
          Uri.parse(req.url),
          headers: {...req.headers, 'Content-Type': 'application/json'},
          body: jsonEncode({'files': {_kGistFileName: {'content': _gistDocContent(merged)}}}),
        );
    if (patchResp.statusCode < 200 || patchResp.statusCode >= 300) {
      _logWarn('Gist PATCH failed ${patchResp.statusCode}: ${patchResp.body}');
      return 0;
    }
    return records.length;
  } catch (e) {
    _logWarn('Gist PATCH error: $e');
    return 0;
  }
}

/// 测试连接：GET 探活，返回 {ok, ms} 或 {ok:false, error}。
/// Gist 模式直接 GET gist URL（access_token 在 query 里，不能剥 query）；
/// 其余模式剥掉 query 后把 /records 结尾换成 /ping。
Future<Map<String, dynamic>> testConnection(String url) async {
  try {
    final sw = Stopwatch()..start();
    final pingUrl = _isGistUrl(url)
        ? url // Gist GET 本身即探活，access_token 在 query 里不能剥
        : (() {
            final base = Uri.parse(url).replace(query: '', fragment: '');
            final path = RegExp(r'/records$').hasMatch(base.path)
                ? base.path.replaceAll(RegExp(r'/records$'), '/ping')
                : base.path;
            return base.replace(path: path).toString();
          })();
    final response = await http.get(Uri.parse(pingUrl), headers: _gistRequest(url).headers);
    final ms = sw.elapsedMilliseconds;
    if (response.statusCode >= 200 && response.statusCode < 300) {
      return {'ok': true, 'ms': ms};
    }
    return {'ok': false, 'ms': ms, 'error': 'HTTP ${response.statusCode}: ${response.body}'};
  } catch (e) {
    return {'ok': false, 'error': '$e'};
  }
}

/// 从远端拉取记录列表（App 设置页「拉取」用）。Gist 模式解析 files.records.json.content。
Future<List<MeasurementRecord>> fetchRemote(String url) async {
  if (_isGistUrl(url)) return _fetchFromGist(url);
  try {
    final response = await http.get(Uri.parse(url));
    if (response.statusCode < 200 || response.statusCode >= 300) return const [];
    final data = _tryDecodeObject(response.body);
    final list = data?['records'];
    if (list is List) {
      return list
          .whereType<Map<String, dynamic>>()
          .map(MeasurementRecord.fromJson)
          .whereType<MeasurementRecord>()
          .toList();
    }
    return const [];
  } catch (_) {
    return const [];
  }
}

Future<List<MeasurementRecord>> _fetchFromGist(String url) async {
  final req = _gistRequest(url);
  try {
    final response = await http.get(Uri.parse(req.url), headers: req.headers);
    if (response.statusCode < 200 || response.statusCode >= 300) return const [];
    final gist = _tryDecodeObject(response.body);
    final file = gist?['files']?[_kGistFileName];
    if (file is Map<String, dynamic> && file['content'] is String) {
      return _parseGistDoc(file['content'] as String);
    }
    return const [];
  } catch (_) {
    return const [];
  }
}

Map<String, dynamic>? _tryDecodeObject(String body) {
  try {
    final decoded = jsonDecode(body);
    if (decoded is Map<String, dynamic>) return decoded;
  } catch (_) {}
  return null;
}
