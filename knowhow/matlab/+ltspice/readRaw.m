function data = readRaw(rawFile, options)
%READRAW Read every plot of an LTspice-style RAW file, binary or ASCII.
%   DATA = ltspice.readRaw(FILE) returns the first plot; DATA.plots holds
%   all plots of the file (ngspice and QSPICE write several plots one after
%   another). Header text may be UTF-8 or UTF-16LE, as spicelib detects it.
%   TracesToRead=NAMES reads only those traces (the axis is always read);
%   Dialect="ltspice"|"qspice"|"ngspice"|"xyce" overrides auto-detection.
arguments
    rawFile (1,1) string {mustBeFile}
    options.TracesToRead = []
    options.Dialect (1,1) string = ""
end
dialect=lower(strtrim(options.Dialect));
if strlength(dialect)>0 && ~ismember(dialect,["ltspice","qspice","ngspice","xyce"])
    error("ltspice:RawDialect","Invalid RAW file dialect: '%s', must be one of 'ltspice', 'qspice', 'ngspice', 'xyce'.",options.Dialect);
end
wanted=localWanted(options.TracesToRead);
f=fopen(rawFile,'rb'); if f<0,error("ltspice:Read","Cannot open %s",rawFile);end
c=onCleanup(@()fclose(f)); bytes=fread(f,inf,'*uint8').'; clear c
plots=struct([]); pos=1; encoding="";
while true
    pos=localSkipBlank(bytes,pos);
    if pos>numel(bytes), break, end
    if isempty(plots)
        encoding=localDetectEncoding(bytes,pos);
        if strlength(encoding)==0
            error("ltspice:RawFormat","Invalid RAW file. Unrecognized encoding: %s",rawFile);
        end
    elseif strlength(localDetectEncoding(bytes,pos))==0
        error("ltspice:RawFormat","Invalid RAW file. Unexpected bytes after plot %d.",numel(plots));
    end
    [plot,pos]=localReadPlot(bytes,pos,rawFile,encoding,dialect,wanted,numel(plots)+1);
    if strlength(dialect)==0, dialect=plot.dialect; end
    if isempty(plots), plots=plot; else, plots(end+1)=plot; end %#ok<AGROW>
end
if isempty(plots), error("ltspice:RawFormat","The RAW file contains no plot: %s",rawFile); end
data=plots(1); data.plots=plots;
end

function [data,pos]=localReadPlot(bytes,pos,rawFile,encoding,dialect,wanted,plotNumber)
utf16=encoding=="utf_16_le";
[header,pos]=localHeader(bytes,pos,utf16,plotNumber);
rawType=lower(header(end));
props=struct(); params=struct(); aliasNames=strings(0,1); aliasFormulas=strings(0,1); back=strings(0,1);
variablesAt=find(lower(strtrim(header))=="variables:",1);
if isempty(variablesAt), error("ltspice:RawFormat","Invalid RAW file. Plot nr. %d has no Variables section.",plotNumber); end
for k=1:variablesAt-1
    line=header(k);
    if startsWith(line,".param")
        pair=split(extractAfter(line,".param"),"=");
        if numel(pair)>=2, params.(matlab.lang.makeValidName(strtrim(pair(1))))=strtrim(join(pair(2:end),"=")); end
    elseif startsWith(line,".alias")
        parts=regexp(char(line),'^\.alias\s+(\S+)\s+(.*)$','tokens','once');
        if ~isempty(parts), aliasNames(end+1,1)=string(parts{1}); aliasFormulas(end+1,1)=strtrim(string(parts{2})); end %#ok<AGROW>
    else
        at=strfind(line,":");
        if isempty(at), continue, end
        label=localTitle(strtrim(extractBefore(line,at(1)))); value=strtrim(extractAfter(line,at(1)));
        props.(matlab.lang.makeValidName(label))=value;
        if label=="Backannotation", back(end+1,1)=value; end %#ok<AGROW>
    end
end
nvar=localCount(props,"No_Variables"); npoint=localCount(props,"No_Points");
if ~isfield(props,"Flags"), error("ltspice:RawFormat","Invalid RAW file. Plot nr. %d has no Flags header.",plotNumber); end
flags=split(lower(props.Flags)).'; flags(flags=="")=[];
supported=["real","complex","double","forward","stepped","log","fastaccess"];
if any(~ismember(flags,supported)) || sum(ismember(flags,["real","complex"]))~=1
    error("ltspice:RawFlags","Unsupported or conflicting RAW flags: %s",join(flags," "));
end
plotName=""; if isfield(props,"Plotname"), plotName=props.Plotname; end
hasAxis=~ismember(lower(plotName),["operating point","transfer function","integrated noise"]);
detected="";
if isfield(props,"Command")
    command=lower(props.Command);
    for name=["ltspice","qspice","ngspice","xyce"], if contains(command,name), detected=name; end, end
end
if strlength(dialect)==0, dialect=detected; end
% Files without a Command header (older ngspice, hand-made fixtures) are read as LTspice.
if strlength(dialect)==0, dialect="ltspice"; end
if any(flags=="complex") || lower(plotName)=="ac analysis", numType="complex";
elseif dialect~="ltspice" || any(flags=="double"), numType="double";
else, numType="real"; end
rows=header(variablesAt+1:end-1);
if numel(rows)~=nvar, error("ltspice:RawFormat","Invalid variable table: %d rows for %d variables.",numel(rows),nvar); end
names=strings(1,nvar); types=strings(1,nvar);
for k=1:nvar
    if contains(rows(k),char(9)), parts=split(strip(rows(k),"left"),char(9)); else, parts=split(strtrim(rows(k))); end
    parts=strtrim(parts);
    if numel(parts)<3 || str2double(parts(1))~=k-1, error("ltspice:RawFormat","Invalid variable row %d.",k); end
    names(k)=parts(2); types(k)=parts(3);
end
dtypes=repmat(numType,1,nvar);
if numType=="real", dtypes(1)="double";
elseif numType=="complex" && dialect=="qspice", dtypes(1)="double"; end
if isempty(wanted), keep=true(1,nvar);
else
    keep=ismember(lower(names),lower(wanted)); if hasAxis, keep(1)=true; end
end
if rawType=="binary:"
    [values,pos]=localBinary(bytes,pos,npoint,dtypes,keep,any(flags=="fastaccess"));
else
    [values,pos]=localAscii(bytes,pos,npoint,nvar,dtypes,keep,utf16,plotNumber);
end
if hasAxis && names(1)=="time", values(:,1)=abs(values(:,1)); end
props.Filename=rawFile; props.Variables=names;
steps=struct([]);
if any(flags=="stepped"), steps=localSteps(rawFile,detected,hasAxis,values,npoint); end
if hasAxis && ~isempty(steps)
    starts=find(values(:,1)==values(1,1));
    if numel(starts)~=numel(steps)
        error("ltspice:RawFormat","The file has a different number of steps than expected. Expecting %d got %d.",numel(steps),numel(starts));
    end
    stops=[starts(2:end)-1;npoint]; ranges=[starts,stops];
elseif ~hasAxis && ~isempty(steps)
    ranges=[(1:npoint)',(1:npoint)'];
else
    ranges=[1,npoint];
end
data=struct();
data.schema="ltspice.raw.v3"; data.path=rawFile; data.plot_number=plotNumber;
data.names=names(keep); data.types=types(keep); data.dtypes=dtypes(keep); data.values=values;
data.all_names=names; data.all_types=types;
data.raw_properties=props; data.spice_params=params;
data.aliases=struct();
for k=1:numel(aliasNames), data.aliases.(matlab.lang.makeValidName(aliasNames(k),"ReplacementStyle","hex"))=aliasFormulas(k); end
data.alias_names=aliasNames; data.alias_formulas=aliasFormulas; data.backannotations=back;
data.flags=flags; data.plot_name=plotName; data.encoding=encoding; data.raw_type=rawType;
data.dialect=dialect; data.has_axis=hasAxis; data.n_points=npoint; data.n_variables=nvar;
data.steps=steps; data.step_ranges=ranges; data.step_count=size(ranges,1);
data.step_index=zeros(npoint,1); for k=1:size(ranges,1), data.step_index(ranges(k,1):ranges(k,2))=k; end
data.is_complex=~isreal(values);
if hasAxis, data.axis_name=names(1); else, data.axis_name=""; end
if data.axis_name=="frequency", data.analysis="ac"; elseif data.axis_name=="time", data.analysis="transient";
elseif ~hasAxis, data.analysis="operating_point"; else, data.analysis="other"; end
valid=matlab.lang.makeUniqueStrings(matlab.lang.makeValidName(cellstr(data.names),"ReplacementStyle","hex"));
signals=struct(); for k=1:numel(valid), signals.(valid{k})=values(:,k); end
data.signals=signals;
end

function [lines,pos]=localHeader(bytes,pos,utf16,plotNumber)
lines=strings(0,1); n=numel(bytes);
while true
    if utf16
        window=bytes(pos:min(n,pos+65535)); m=floor(numel(window)/2);
        hit=find(window(1:2:2*m-1)==10 & window(2:2:2*m)==0,1);
        if isempty(hit), stop=pos+2*m; next=stop; else, stop=pos+2*(hit-1); next=stop+2; end
        if stop>pos, line=string(native2unicode(bytes(pos:stop-1),'UTF-16LE')); else, line=""; end
    else
        hit=find(bytes(pos:n)==10,1);
        if isempty(hit), stop=n+1; next=stop; else, stop=pos+hit-1; next=stop+1; end
        if stop>pos, line=string(native2unicode(bytes(pos:stop-1),'UTF-8')); else, line=""; end
    end
    line=strip(line,"right",char(13)); lines(end+1,1)=line; pos=next; %#ok<AGROW>
    if ismember(lower(line),["binary:","values:"]), return, end
    if isempty(hit) || pos>n
        error("ltspice:RawFormat","Invalid RAW file. Plot nr. %d: header is incomplete.",plotNumber);
    end
end
end

function [values,pos]=localBinary(bytes,pos,npoint,dtypes,keep,fastAccess)
sizes=arrayfun(@localSize,dtypes); need=npoint*sum(sizes); available=numel(bytes)-pos+1;
if available<need, error("ltspice:RawTruncated","Binary RAW payload is truncated."); end
payload=bytes(pos:pos+need-1); pos=pos+need;
cols=find(keep); values=zeros(npoint,numel(cols));
if any(dtypes(keep)=="complex"), values=complex(values); end
if fastAccess
    offsets=[0,cumsum(sizes*npoint)];
    for j=1:numel(cols)
        k=cols(j); block=payload(offsets(k)+1:offsets(k+1)); values(:,j)=localDecode(block,dtypes(k));
    end
else
    records=reshape(payload,sum(sizes),npoint); offsets=[0,cumsum(sizes)];
    for j=1:numel(cols)
        k=cols(j); block=records(offsets(k)+1:offsets(k+1),:); values(:,j)=localDecode(block(:).',dtypes(k));
    end
end
end

function v=localDecode(block,dtype)
switch dtype
    case "real", v=double(localTypecast(block,'single'));
    case "double", v=localTypecast(block,'double');
    otherwise, p=localTypecast(block,'double'); v=complex(p(1:2:end),p(2:2:end));
end
v=v(:);
end

function v=localTypecast(block,precision)
v=typecast(uint8(block(:).'),precision); [~,~,endian]=computer; if endian=='B', v=swapbytes(v); end
end

function s=localSize(dtype)
switch dtype, case "real", s=4; case "double", s=8; otherwise, s=16; end
end

function [values,pos]=localAscii(bytes,pos,npoint,nvar,dtypes,keep,utf16,plotNumber)
if utf16, text=native2unicode(bytes(pos:end),'UTF-16LE'); else, text=native2unicode(bytes(pos:end),'UTF-8'); end
breaks=[0,find(text==newline)]; if breaks(end)<numel(text), breaks(end+1)=numel(text)+1; end
cols=find(keep); values=zeros(npoint,numel(cols)); if any(dtypes(keep)=="complex"), values=complex(values); end
map=zeros(1,nvar); map(cols)=1:numel(cols);
line=1; nlines=numel(breaks)-1;
for point=1:npoint
    variable=1;
    while variable<=nvar
        if line>nlines, error("ltspice:RawFormat","Invalid RAW file. Plot nr. %d: end of file encountered too early.",plotNumber); end
        entry=strtrim(text(breaks(line)+1:breaks(line+1)-1)); line=line+1;
        if isempty(entry), continue, end
        if variable==1
            parts=regexp(entry,'^(\d+)\s+(.+)$','tokens','once');
            if isempty(parts), error("ltspice:RawFormat","Invalid point row %d.",point); end
            if str2double(parts{1})~=point-1
                error("ltspice:RawFormat","Invalid RAW file. Plot nr. %d: point is not in sequence (%d != %s).",plotNumber,point-1,parts{1});
            end
            entry=parts{2};
        end
        value=localAsciiValue(entry);
        if ~isfinite(value), error("ltspice:RawFormat","Missing variable %d at point %d.",variable,point); end
        if map(variable)>0, values(point,map(variable))=value; end
        variable=variable+1;
    end
end
while line<=nlines && isempty(strtrim(text(breaks(line)+1:breaks(line+1)-1))), line=line+1; end
consumed=text(1:min(numel(text),breaks(line)));
if utf16, pos=pos+2*numel(consumed); else, pos=pos+numel(unicode2native(consumed,'UTF-8')); end
end

function value=localAsciiValue(text)
pair=regexp(text,'^\(?\s*([+\-0-9.eE]+)\s*,\s*([+\-0-9.eE]+)\s*\)?$','tokens','once');
if ~isempty(pair), value=complex(str2double(pair{1}),str2double(pair{2})); return, end
value=str2double(text);
end

function steps=localSteps(rawFile,detected,hasAxis,values,npoint)
steps=struct([]);
[folder,stem,extension]=fileparts(rawFile); logFile=fullfile(folder,stem+".log");
if detected=="ltspice" && lower(extension)==".raw" && isfile(logFile)
    f=fopen(logFile,'rb'); c=onCleanup(@()fclose(f)); raw=fread(f,inf,'*uint8').'; clear c
    if numel(raw)>=2 && any(raw(2:2:end)==0), text=native2unicode(raw,'UTF-16LE'); else, text=native2unicode(raw,'UTF-8'); end
    rows=regexp(text,'(?m)^\.step\s+([^\r\n]*)','tokens');
    for k=1:numel(rows)
        entry=struct();
        for token=split(string(strtrim(rows{k}{1})))'
            pair=split(token,"=");
            if numel(pair)~=2, continue, end
            number=str2double(pair(2));
            if isfinite(number), entry.(matlab.lang.makeValidName(pair(1)))=number; else, entry.(matlab.lang.makeValidName(pair(1)))=pair(2); end
        end
        if isempty(steps), steps=entry; else, steps=localAppend(steps,entry); end
    end
end
if isempty(steps)
    % No step table in a log beside the file: count the runs as spicelib does.
    if hasAxis, count=nnz(values(:,1)==values(1,1)); else, count=npoint; end
    steps=struct('run',num2cell(1:count));
end
end

function list=localAppend(list,entry)
names=union(fieldnames(list),fieldnames(entry),'stable');
for k=1:numel(names)
    if ~isfield(list,names{k}), [list.(names{k})]=deal(missing); end
    if ~isfield(entry,names{k}), entry.(names{k})=missing; end
end
list(end+1)=orderfields(entry,list(1));
end

function encoding=localDetectEncoding(bytes,pos)
encoding=""; head=bytes(pos:min(numel(bytes),pos+5));
if numel(head)<6, return, end
if isequal(char(head),'Title:'), encoding="utf_8";
elseif isequal(head,uint8([84 0 105 0 116 0])), encoding="utf_16_le";
end
end

function pos=localSkipBlank(bytes,pos)
% Blank bytes between plots (line ends, padding, the zero half of UTF-16 blanks).
while pos<=numel(bytes) && any(bytes(pos)==uint8([0 9 10 13 32])), pos=pos+1; end
end

function n=localCount(props,key)
if ~isfield(props,key), error("ltspice:RawFormat","Missing RAW header: %s",strrep(key,"_"," ")); end
n=str2double(props.(key));
if ~isscalar(n)||~isfinite(n)||n<1||fix(n)~=n, error("ltspice:RawFormat","Invalid %s count.",strrep(key,"_"," ")); end
end

function label=localTitle(label)
words=split(lower(label)," ");
for k=1:numel(words), if strlength(words(k))>0, w=char(words(k)); w(1)=upper(w(1)); words(k)=string(w); end, end
label=join(words," ");
end

function wanted=localWanted(value)
if isempty(value), wanted=strings(0,1); return, end
value=string(value);
if isscalar(value)
    if value=="*", wanted=strings(0,1); return, end
    value=strtrim(split(value,","));
end
wanted=value(:);
end
