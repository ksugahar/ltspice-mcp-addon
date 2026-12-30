function value = engineeringNumber(text)
%ENGINEERINGNUMBER Number of a SPICE value as LTspice reads it, NaN if none.
%   Factors: f p n u (or a micro sign) mil m k meg g t. The factor may stand
%   for the decimal point (4k7, 4R7, 1meg5). What follows is a unit.
micro = [char(181) char(956)];
s = replace(lower(strtrim(char(text))), {micro(1), micro(2)}, 'u');
t = regexp(s, '^([-+]?)(\d+\.?\d*|\.\d+)(e[-+]?\d+|)(meg|mil|[tgkmunpfr]|)(\d*)', 'tokens', 'once');
if isempty(t), value = NaN; return, end
number = t{2};
if ~isempty(t{4}) && ~isempty(t{5}) && isempty(t{3}) && ~contains(number, '.') && ~strcmp(t{4}, 'mil')
    number = [number '.' t{5}];
end
value = str2double([t{1} number t{3}]);
if ~isempty(t{4})
    factor = struct('t', 1e12, 'g', 1e9, 'meg', 1e6, 'k', 1e3, 'r', 1, 'm', 1e-3, ...
        'mil', 25.4e-6, 'u', 1e-6, 'n', 1e-9, 'p', 1e-12, 'f', 1e-15);
    value = value * factor.(t{4});
end
end
