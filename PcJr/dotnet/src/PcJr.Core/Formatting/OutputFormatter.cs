using System.Text;
using System.Text.Json;

namespace PcJr.Core.Formatting;

public static class OutputFormatter
{
    private static string Cell(object? value) => value switch
    {
        null => "",
        bool b => b ? "true" : "false",
        string s => s.Replace('\r', ' ').Replace('\n', ' '),
        _ => Convert.ToString(value, System.Globalization.CultureInfo.InvariantCulture)?.Replace('\r', ' ').Replace('\n', ' ') ?? ""
    };

    public static string FormatRows(
        IReadOnlyList<Dictionary<string, object?>> rows,
        IReadOnlyList<string> columns,
        string format = "table",
        int maxColWidth = 48)
    {
        return format.ToLowerInvariant() switch
        {
            "json" => JsonSerializer.Serialize(rows, new JsonSerializerOptions { WriteIndented = true }),
            "tsv" => FormatTsv(rows, columns),
            "fwv" => FormatFwv(rows, columns, maxColWidth, includeHeadersUpper: false, includeSeparator: false),
            "table" => rows.Count == 0
                ? "(none)"
                : FormatFwv(rows, columns, maxColWidth, includeHeadersUpper: true, includeSeparator: true),
            _ => throw new ArgumentException($"Unsupported format: {format} (expected table, fwv, tsv, json)")
        };
    }

    private static string FormatTsv(IReadOnlyList<Dictionary<string, object?>> rows, IReadOnlyList<string> columns)
    {
        var sb = new StringBuilder();
        sb.AppendJoin('\t', columns);
        foreach (var row in rows)
        {
            sb.AppendLine();
            sb.AppendJoin('\t', columns.Select(c => Cell(row.GetValueOrDefault(c)).Replace('\t', ' ')));
        }
        return sb.ToString();
    }

    private static string FormatFwv(
        IReadOnlyList<Dictionary<string, object?>> rows,
        IReadOnlyList<string> columns,
        int maxColWidth,
        bool includeHeadersUpper,
        bool includeSeparator)
    {
        var widths = new int[columns.Count];
        for (int i = 0; i < columns.Count; i++)
        {
            int w = columns[i].Length;
            foreach (var row in rows)
                w = Math.Max(w, Cell(row.GetValueOrDefault(columns[i])).Length);
            widths[i] = Math.Min(w, maxColWidth);
        }

        string Render(IReadOnlyList<string> vals)
        {
            var parts = new string[vals.Count];
            for (int i = 0; i < vals.Count; i++)
            {
                var v = vals[i];
                if (v.Length > widths[i])
                    v = widths[i] > 1 ? v[..(widths[i] - 1)] + "~" : v[..1];
                parts[i] = v.PadRight(widths[i]);
            }
            return string.Join("  ", parts).TrimEnd();
        }

        var sb = new StringBuilder();
        sb.Append(Render(includeHeadersUpper ? columns.Select(c => c.ToUpperInvariant()).ToList() : columns));
        if (includeSeparator)
        {
            sb.AppendLine();
            sb.Append(string.Join("  ", widths.Select(w => new string('-', w))));
        }
        foreach (var row in rows)
        {
            sb.AppendLine();
            sb.Append(Render(columns.Select(c => Cell(row.GetValueOrDefault(c))).ToList()));
        }
        return sb.ToString();
    }
}
