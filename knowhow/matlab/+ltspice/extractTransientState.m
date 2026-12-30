function state=extractTransientState(raw,options)
%EXTRACTTRANSIENTSTATE Extract capacitor-node voltages and inductor currents.
arguments, raw; options.Step (1,1) double {mustBeInteger,mustBePositive}=1; options.NetlistFile (1,1) string=""; end
if isa(raw,"ltspice.RawRead"),data=raw.Data;elseif isstruct(raw)&&isfield(raw,"waveform"),data=raw.waveform;elseif isstruct(raw),data=raw;else,error("ltspice:StateInput","raw must be RawRead or RAW/run struct.");end
range=data.step_ranges(options.Step,:); names=data.names; values=data.values(range(2),:);
nodeNames=strings(0,1); nodeValues=zeros(0,1); inductorNames=strings(0,1); inductorValues=zeros(0,1);
for k=2:numel(names)
 name=names(k); voltage=regexp(char(name),'^V\((.+)\)$','tokens','once','ignorecase'); current=regexp(char(name),'^I\(((?:[^():]+:)*L[^)]+)\)$','tokens','once','ignorecase');
 if ~isempty(voltage),nodeNames(end+1,1)=string(voltage{1});nodeValues(end+1,1)=real(values(k));
 elseif ~isempty(current),inductorNames(end+1,1)=string(current{1});inductorValues(end+1,1)=real(values(k));end
end
inductorLike=~cellfun(@isempty,regexp(cellstr(names),'^I\((?:L|.*:L)','once','ignorecase'));
captured="I("+inductorNames+")";missing=names(inductorLike&~ismember(upper(names),upper(captured)));
if ~isempty(missing),error("ltspice:StateTraceUnsupported","Inductor state trace(s) could not be represented: %s.",join(missing,", "));end
if strlength(options.NetlistFile)>0
 [required,owners,unknown]=requiredStateTraces(options.NetlistFile);
 absent=~ismember(lower(required),lower(names));
 if any(absent&owners~="")
  k=find(absent&owners~="",1);
  error("ltspice:MissingSubcircuitState", ...
   "The state of subcircuit instance %s was not saved: %s. Add explicit .save traces before interval handoff.",owners(k),join(required(absent&owners==owners(k)),", "));
 elseif any(absent)
  error("ltspice:MissingTransientState", ...
   "The state of these inductors or capacitor nodes was not saved: %s. Add them to .save before interval handoff.",join(required(absent),", "));
 end
 for k=1:numel(unknown)
  if ~any(startsWith(lower(names),["v(","i("]+lower(unknown(k))+":"))
   error("ltspice:MissingSubcircuitState", ...
    "No internal state traces were saved for subcircuit instance %s. Add explicit .save traces before interval handoff.",unknown(k));
  end
 end
end
state=struct("schema","ltspice.transient_state.v1","time_s",real(values(1)), ...
 "node_names",nodeNames,"node_voltages_V",nodeValues, ...
 "inductor_names",inductorNames,"inductor_currents_A",inductorValues);
end

function [required,owners,unknown]=requiredStateTraces(netlistFile)
% Traces that hold the whole state: I(L) of every inductor and V(node) of both
% ends of every capacitor, in subcircuits as LTspice names them (X1:X2:node).
% OWNERS is the top-level instance ("" for a top-level part); UNKNOWN are the
% instances whose definition is in a library that was not found.
manifest=ltspice.collectDependencies(netlistFile);
definitions=containers.Map('KeyType','char','ValueType','any');globals=["0","gnd"];
empty=struct("direct",false,"unsupported",false,"children",strings(0,1),"ports",strings(1,0),"cards",{cell(1,0)});
top=empty;open=strings(1,0);
for file=manifest.local_files(:).'
 lines=splitlines(string(fileread(file)));
 if file==manifest.root&&~isempty(lines),lines(1)=[];end
 for line=joinedCards(lines)
  tokens=split(line).';head=lower(tokens(1));
  if head==".subckt"&&numel(tokens)>=2
   name=lower(tokens(2));item=empty;item.ports=lower(tokens(3:lastPlain(tokens)));
   if isKey(definitions,char(name)),name=name+" (repeated)";end
   definitions(char(name))=item;open(end+1)=name; %#ok<AGROW>
   continue
  elseif head==".ends",if ~isempty(open),open(end)=[];end;continue
  elseif head==".global",globals=[globals,lower(tokens(2:end))];continue %#ok<AGROW>
  elseif startsWith(head,"."),continue,end
  if isempty(open)
   if startsWith(head,["t","o"])||isMemoryBehavioralSource(head,line)
    error("ltspice:UnsupportedTransientState", ...
     "Top-level element %s has history that cannot be restored by node-voltage/inductor-current handoff.",tokens(1));
   end
   item=top;
  else,item=definitions(char(open(end)));end
  if startsWith(head,["l","c"]),item.direct=true;item.cards{end+1}=tokens;
  elseif startsWith(head,["d","q","m","j","z","t","o"])||isMemoryBehavioralSource(head,line),item.unsupported=true;
  elseif startsWith(head,"x"),item.children(end+1,1)=subcircuitName(tokens);item.cards{end+1}=tokens;end
  if isempty(open),top=item;else,definitions(char(open(end)))=item;end
 end
end
refuseDeviceState(definitions,top);
required=strings(1,0);owners=strings(1,0);unknown=strings(1,0);
expand(top.cards,"",strings(1,0),strings(1,0),"",0);
[~,first]=unique(lower(required),'stable');required=required(first);owners=owners(first);
 function expand(cards,prefix,ports,outer,owner,depth)
  if depth>50,return,end
  for c=1:numel(cards)
   card=cards{c};kind=lower(extractBefore(card(1),2));
   if kind=="l",add("I("+prefix+card(1)+")",owner);
   elseif kind=="c"
    for node=nodeNames(card(2:min(3,end)),prefix,ports,outer),if ~any(node==["0","gnd"]),add("V("+node+")",owner);end,end
   else
    instance=prefix+card(1);self=owner;if self=="",self=card(1);end
    type=subcircuitName(card);
    if ~isKey(definitions,char(type)),unknown(end+1)=instance;continue,end %#ok<AGROW>
    item=definitions(char(type));last=find(lower(card)==type,1,'last');
    nodes=nodeNames(card(2:last-1),prefix,ports,outer);count=min(numel(nodes),numel(item.ports));
    expand(item.cards,instance+":",item.ports(1:count),nodes(1:count),self,depth+1);
   end
  end
 end
 function add(trace,owner),required(end+1)=trace;owners(end+1)=owner;end
 function nodes=nodeNames(nodes,prefix,ports,outer)
  nodes=lower(nodes);
  for n=1:numel(nodes)
   port=find(ports==nodes(n),1);
   if ~isempty(port),nodes(n)=outer(port);
   elseif ~any(nodes(n)==globals),nodes(n)=lower(prefix)+nodes(n);end
  end
 end
end

function cards=joinedCards(lines)
% Lines without comments, '+' lines joined, blanks around '=' removed.
cards=strings(1,0);
for line=lines(:).'
 text=strtrim(regexprep(line,';.*$',''));
 if text==""||startsWith(text,"*"),continue,end
 if startsWith(text,"+")
  if ~isempty(cards),cards(end)=cards(end)+" "+strtrim(extractAfter(text,1));end
 else,cards(end+1)=text;end %#ok<AGROW>
end
cards=strtrim(regexprep(regexprep(cards,'\s*=\s*','='),'\s+',' '));
end

function last=lastPlain(tokens)
% Index of the last token before the parameters.
stop=find(contains(tokens,"=")|startsWith(lower(tokens),"params:"),1);
if isempty(stop),last=numel(tokens);else,last=stop-1;end
end

function refuseDeviceState(definitions,top)
stateful=containers.Map('KeyType','char','ValueType','double');keysList=string(keys(definitions));
for key=keysList
 item=definitions(char(key));stateful(char(key))=double(item.direct)+2*double(item.unsupported);
end
changed=true;
while changed
 changed=false;
 for key=keysList
  if stateful(char(key))>=2,continue,end
  children=definitions(char(key)).children;
  known=children(arrayfun(@(x)isKey(stateful,char(x)),children));
  childStates=arrayfun(@(x)stateful(char(x)),known);
  if any(childStates>=2),stateful(char(key))=2;changed=true;
  elseif any(childStates==1)&&stateful(char(key))==0,stateful(char(key))=1;changed=true;end
 end
end
for card=top.cards
 tokens=card{1};if ~startsWith(lower(tokens(1)),"x"),continue,end
 type=subcircuitName(tokens);
 if isKey(stateful,char(type))&&stateful(char(type))>=2
  error("ltspice:UnsupportedSubcircuitState", ...
   "Subcircuit instance %s contains device-internal state that cannot be completely restored by node-voltage/inductor-current handoff.",tokens(1));
 end
end
end

function tf=isMemoryBehavioralSource(head,line)
expression=lower(regexprep(line,'\s+',''));
tf=startsWith(head,"b")&&any(contains(expression,["idt(","idtmod(","sdt(","ddt(","delay("]));
end

function name=subcircuitName(tokens)
index=lastPlain(tokens);
if index<2,name="";else,name=lower(tokens(index));end
end
