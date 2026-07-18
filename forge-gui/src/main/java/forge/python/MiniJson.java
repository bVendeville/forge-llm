package forge.python;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal JSON parser for the remote-seat answer bodies (objects, arrays,
 * strings, numbers, booleans, null). Kept dependency-free on purpose: the
 * desktop classpath has no JSON library and we don't want to add one.
 */
final class MiniJson {

    private final String s;
    private int i;

    private MiniJson(final String s) {
        this.s = s;
    }

    static Object parse(final String text) {
        final MiniJson p = new MiniJson(text == null ? "" : text);
        p.ws();
        if (p.i >= p.s.length()) {
            return null;
        }
        final Object v = p.value();
        p.ws();
        return v;
    }

    private Object value() {
        ws();
        if (i >= s.length()) {
            throw err("unexpected end of input");
        }
        final char c = s.charAt(i);
        switch (c) {
        case '{': return object();
        case '[': return array();
        case '"': return string();
        case 't': expect("true"); return Boolean.TRUE;
        case 'f': expect("false"); return Boolean.FALSE;
        case 'n': expect("null"); return null;
        default: return number();
        }
    }

    private Map<String, Object> object() {
        final Map<String, Object> m = new LinkedHashMap<>();
        i++; // {
        ws();
        if (peek() == '}') {
            i++;
            return m;
        }
        while (true) {
            ws();
            final String key = string();
            ws();
            if (peek() != ':') {
                throw err("expected ':'");
            }
            i++;
            m.put(key, value());
            ws();
            final char c = peek();
            if (c == ',') {
                i++;
                continue;
            }
            if (c == '}') {
                i++;
                return m;
            }
            throw err("expected ',' or '}'");
        }
    }

    private List<Object> array() {
        final List<Object> l = new ArrayList<>();
        i++; // [
        ws();
        if (peek() == ']') {
            i++;
            return l;
        }
        while (true) {
            l.add(value());
            ws();
            final char c = peek();
            if (c == ',') {
                i++;
                continue;
            }
            if (c == ']') {
                i++;
                return l;
            }
            throw err("expected ',' or ']'");
        }
    }

    private String string() {
        if (peek() != '"') {
            throw err("expected string");
        }
        i++;
        final StringBuilder sb = new StringBuilder();
        while (i < s.length()) {
            final char c = s.charAt(i++);
            if (c == '"') {
                return sb.toString();
            }
            if (c == '\\') {
                final char e = s.charAt(i++);
                switch (e) {
                case '"': sb.append('"'); break;
                case '\\': sb.append('\\'); break;
                case '/': sb.append('/'); break;
                case 'b': sb.append('\b'); break;
                case 'f': sb.append('\f'); break;
                case 'n': sb.append('\n'); break;
                case 'r': sb.append('\r'); break;
                case 't': sb.append('\t'); break;
                case 'u':
                    sb.append((char) Integer.parseInt(s.substring(i, i + 4), 16));
                    i += 4;
                    break;
                default: throw err("bad escape \\" + e);
                }
            } else {
                sb.append(c);
            }
        }
        throw err("unterminated string");
    }

    private Object number() {
        final int start = i;
        while (i < s.length() && "+-0123456789.eE".indexOf(s.charAt(i)) >= 0) {
            i++;
        }
        final String tok = s.substring(start, i);
        if (tok.isEmpty()) {
            throw err("unexpected character '" + s.charAt(i) + "'");
        }
        if (tok.indexOf('.') >= 0 || tok.indexOf('e') >= 0 || tok.indexOf('E') >= 0) {
            return Double.parseDouble(tok);
        }
        return Long.parseLong(tok);
    }

    private void expect(final String word) {
        if (!s.startsWith(word, i)) {
            throw err("expected '" + word + "'");
        }
        i += word.length();
    }

    private char peek() {
        return i < s.length() ? s.charAt(i) : '\0';
    }

    private void ws() {
        while (i < s.length() && Character.isWhitespace(s.charAt(i))) {
            i++;
        }
    }

    private IllegalArgumentException err(final String msg) {
        return new IllegalArgumentException("JSON: " + msg + " at offset " + i);
    }
}
