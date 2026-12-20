classdef SchematicEditor < handle
    %SCHEMATICEDITOR Edit LTspice .asc schematics with spicelib AscEditor semantics.
    %   The schematic is edited as text, so lines this editor does not change
    %   keep their bytes, order and encoding. Every edit spicelib records is
    %   recorded in NetlistUpdates (Name, Value, Type as strings, Type being
    %   the spicelib UpdateType name). Components inside a hierarchical block
    %   are addressed as "X1:R1"; the block's own .asc is edited and is saved
    %   to its own file when this schematic is saved, as spicelib does.
    properties (SetAccess=private)
        SourcePath (1,1) string
        Text (1,1) string
        LibraryPaths (1,:) string = strings(1,0)
        LineEnding (1,1) string = string(newline)
        Encoding (1,1) string = "UTF-8"
        NetlistUpdates struct = struct('Name',{},'Value',{},'Type',{})
        UpdatePermission (1,1) string = "Initializing"
        CanvasUpdated (1,1) logical = false
    end
    properties (Access=private)
        HasBom (1,1) logical = false
        SimulatorPaths = []
        SubEditors
    end
    properties (Dependent)
        circuit_file
        custom_lib_paths
        simulator_lib_paths
        editor
        symbol_cache
        was_modified
    end
    properties (Constant, Hidden)
        UniqueInstructions = [".AC",".DC",".TRAN",".NOISE",".TF"]
        SpiceParameters = ["Value","Value2","SpiceModel","SpiceLine","SpiceLine2"]
        SpiceParametersReduced = ["SpiceLine","SpiceLine2"]
        Rotations = ["R0","R90","R180","R270","M0","M90","M180","M270"]
    end
    methods
        function obj=SchematicEditor(path,encoding)
            arguments
                path (1,1) string {mustBeFile}
                encoding (1,1) string = "autodetect"
            end
            [~,~,extension]=fileparts(path);
            if lower(string(extension))~=".asc", error("ltspice:SchematicRequired","SchematicEditor requires .asc."); end
            obj.SourcePath=path;
            if encoding~="autodetect", obj.Encoding=encoding; end
            obj.loadText(encoding=="autodetect");
        end

        %% Dependent properties
        function x=get.circuit_file(obj), x=obj.SourcePath; end
        function x=get.custom_lib_paths(obj), x=obj.LibraryPaths; end
        function x=get.editor(obj), x=obj; end
        function x=get.symbol_cache(~), x=ltspice.SchematicEditor.symbolCache(); end
        function x=get.was_modified(obj), x=obj.updated(); end
        function x=get.simulator_lib_paths(obj)
            if isempty(obj.SimulatorPaths)
                try
                    x=string(ltspice.LTspice.getDefaultLibraryPaths());
                catch
                    x=strings(1,0);
                end
                x=reshape(x,1,[]);
            else
                x=obj.SimulatorPaths;
            end
        end

        %% Update tracking
        function permission=beginUpdate(obj), permission=obj.UpdatePermission; end
        function endUpdate(obj,name,value,type)
            obj.addUpdate(name,value,type); obj.CanvasUpdated=true;
        end
        function answer=updated(obj), answer=obj.CanvasUpdated||~isempty(obj.NetlistUpdates); end
        function answer=isReadOnly(~), answer=false; end

        %% Components
        function references=getComponents(obj,prefixes)
            if nargin<2, prefixes="*"; end
            blocks=obj.componentBlocks(splitlines(obj.Text));
            references=reshape([blocks.reference],[],1);
            if isempty(references), references=strings(0,1); end
            if ~(isscalar(string(prefixes))&&string(prefixes)=="*")
                allowed=char(join(string(prefixes),""));
                keep=arrayfun(@(r)strlength(r)>0&&any(extractBetween(r,1,1)==string(num2cell(allowed))),references);
                references=references(keep);
            end
        end
        function component=getComponent(obj,reference)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, component=owner.getComponent(ref); return, end
            [lines,block]=obj.findBlock(ref);
            [names,values]=obj.attributes(lines,block);
            [symbol,position,rotation]=obj.symbolOf(lines,block);
            attributes=struct();
            for k=1:numel(names), attributes.(matlab.lang.makeValidName(names(k)))=values(k); end
            component=struct('reference',block.reference,'symbol',symbol,'position',position, ...
                'rotation',rotation,'attributes',attributes);
        end
        function value=getComponentValue(obj,reference)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, value=owner.getComponentValue(ref); return, end
            [lines,block]=obj.findBlock(ref);[names,values]=obj.attributes(lines,block);
            parts=values(ismember(names,["Value","Value2"]));
            if isempty(parts), error("ltspice:ValueNotFound","Component %s does not have a Value attribute",ref); end
            order=[values(names=="Value"),values(names=="Value2")]; value=join(order," ");
        end
        function setComponentValue(obj,reference,value)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, owner.setComponentValue(ref,value); return, end
            text=localValueText(value);
            [lines,block]=obj.findBlock(ref);names=obj.attributes(lines,block);
            if ~any(names=="Value"), error("ltspice:ValueNotFound","Component %s does not have a Value attribute",ref); end
            obj.requirePermission(ref);
            lines=obj.setAttributeRow(lines,block,"Value",text); obj.setLines(lines);
            obj.endUpdate(block.reference,text,"UpdateComponentValue");
        end
        function setComponentValues(obj,varargin)
            values=localPairs(varargin); names=fieldnames(values);
            for k=1:numel(names), obj.setComponentValue(string(names{k}),values.(names{k})); end
        end
        function value=getComponentFloatValue(obj,reference)
            value=localScanEng(obj.getComponentValue(reference));
        end
        function value=getComponentAttribute(obj,reference,attribute)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, value=owner.getComponentAttribute(ref,attribute); return, end
            [lines,block]=obj.findBlock(ref);[names,values]=obj.attributes(lines,block);
            row=find(names==string(attribute),1);
            if isempty(row), error("ltspice:AttributeNotFound","Component %s has no attribute %s",ref,attribute); end
            value=values(row);
        end
        function setComponentAttribute(obj,reference,attribute,value)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, owner.setComponentAttribute(ref,attribute,value); return, end
            [lines,block]=obj.findBlock(ref);
            lines=obj.setAttributeRow(lines,block,string(attribute),localValueText(value));
            obj.setLines(lines); obj.CanvasUpdated=true;
        end
        function parameters=getComponentParameters(obj,reference,asDicts)
            if nargin<3, asDicts=false; end
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, parameters=owner.getComponentParameters(ref,asDicts); return, end
            [lines,block]=obj.findBlock(ref);[names,values]=obj.attributes(lines,block);
            parameters=struct();
            for k=1:numel(names)
                if ~ismember(names(k),obj.SpiceParameters), continue, end
                key=matlab.lang.makeValidName(names(k)); parameters.(key)=values(k);
                if ismember(names(k),obj.SpiceParametersReduced)
                    [subNames,subValues]=localParamPairs(values(k));
                    if isempty(subNames), continue, end
                    sub=struct();
                    for j=1:numel(subNames), sub.(matlab.lang.makeValidName(subNames(j)))=localTryConvert(subValues(j)); end
                    if asDicts
                        parameters.(key)=sub;
                    else
                        f=fieldnames(sub); for j=1:numel(f), parameters.(f{j})=sub.(f{j}); end
                    end
                end
            end
        end
        function setComponentParameters(obj,reference,varargin)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, owner.setComponentParameters(ref,varargin{:}); return, end
            obj.requirePermission(ref);
            [keys,raw]=localPairsOrdered(varargin);
            for k=1:numel(keys)
                key=keys(k);
                if isempty(raw{k}), text=missing; else, text=strtrim(localValueText(raw{k})); end
                [lines,block]=obj.findBlock(ref);[names,attrValues]=obj.attributes(lines,block);
                type="";
                if ismember(key,names)&&ismember(key,obj.SpiceParameters)
                    if ismissing(text), lines=obj.removeAttributeRow(lines,block,key);
                    else, lines=obj.setAttributeRow(lines,block,key,text); end
                    type="UpdateComponentParameter";
                else
                    found=false;
                    for container=obj.SpiceParametersReduced
                        row=find(names==container,1); if isempty(row), continue, end
                        [subNames,subValues]=localParamPairs(attrValues(row));
                        hit=find(subNames==key,1); if isempty(hit), continue, end
                        if ismissing(text)
                            subNames(hit)=[];subValues(hit)=[];type="DeleteComponentParameter";
                        else
                            subValues(hit)=text;type="UpdateComponentParameter";
                        end
                        lines=obj.setAttributeRow(lines,block,container,localJoinPairs(subNames,subValues));
                        [~,block]=obj.findBlockIn(lines,ref); found=true;
                    end
                    if ~found&&~ismissing(text)
                        if ismember(key,obj.SpiceParameters)
                            lines=obj.setAttributeRow(lines,block,key,text);type="UpdateComponentParameter";
                        else
                            row=find(names=="SpiceLine",1);
                            if isempty(row), line=key+"="+text;
                            else, [subNames,subValues]=localParamPairs(attrValues(row));line=localJoinPairs([subNames,key],[subValues,text]); end
                            lines=obj.setAttributeRow(lines,block,"SpiceLine",line);type="AddComponentParameter";
                        end
                    end
                end
                obj.setLines(lines);
                if strlength(type)>0
                    if ismissing(text), recorded=""; else, recorded=text; end
                    obj.endUpdate(block.reference+":"+key,recorded,type);
                end
            end
        end
        function nodes=getComponentNodes(obj,reference)
            % Nodes come from LTspice's own netlist of this schematic.
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, nodes=owner.getComponentNodes(ref); return, end
            folder=fileparts(obj.SourcePath);[~,stem]=fileparts(obj.SourcePath);
            [~,unique]=fileparts(tempname); temporary=fullfile(folder,stem+"_nodes_"+unique+".asc");
            output=string(tempname("C:\temp")); if ~ispc, output=string(tempname); end
            cleanup=onCleanup(@()localDelete(temporary,output));
            obj.writeFile(temporary);
            converted=ltspice.schematicToNetlist(temporary,OutputDirectory=output);
            net=ltspice.SpiceEditor(converted.netlist);
            try
                nodes=net.getComponentNodes(ref);
            catch firstError
                if startsWith(upper(ref),"X"), nodes=net.getComponentNodes("X"+char(167)+ref); else, rethrow(firstError); end
            end
            clear cleanup
        end
        function [position,rotation]=getComponentPosition(obj,reference)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, [position,rotation]=owner.getComponentPosition(ref); return, end
            [lines,block]=obj.findBlock(ref);[~,position,rotation]=obj.symbolOf(lines,block);
        end
        function setComponentPosition(obj,reference,position,rotation)
            [owner,ref]=obj.resolve(reference);
            if nargin<4, [~,rotation]=owner.getComponentPosition(ref); end
            if owner~=obj, owner.setComponentPosition(ref,position,rotation); return, end
            rotation=upper(string(rotation));
            if ~ismember(rotation,obj.Rotations), error("ltspice:Rotation","Invalid rotation: %s",rotation); end
            [lines,block]=obj.findBlock(ref);[symbol]=obj.symbolOf(lines,block);
            lines(block.symbolRow)=sprintf("SYMBOL %s %d %d %s",symbol,round(position(1)),round(position(2)),rotation);
            obj.setLines(lines); obj.CanvasUpdated=true;
        end
        function addComponent(obj,symbol,reference,position,rotation,value,attributes)
            arguments
                obj
                symbol (1,1) string
                reference (1,1) string
                position (1,2) double
                rotation (1,1) string = "R0"
                value (1,1) string = ""
                attributes (1,1) struct = struct()
            end
            if strlength(reference)==0, error("ltspice:EmptyReference","Component reference cannot be empty"); end
            if any(strcmpi(obj.getComponents(),reference)), error("ltspice:DuplicateComponent","Component %s already exists in the schematic",reference); end
            rotation=upper(rotation);
            if ~ismember(rotation,obj.Rotations), error("ltspice:Rotation","Invalid rotation: %s",rotation); end
            block=[sprintf("SYMBOL %s %d %d %s",symbol,round(position(1)),round(position(2)),rotation);"SYMATTR InstName "+reference];
            if strlength(value)>0, block(end+1)="SYMATTR Value "+value; end
            names=fieldnames(attributes);
            for k=1:numel(names), block(end+1)="SYMATTR "+names{k}+" "+localValueText(attributes.(names{k})); end %#ok<AGROW>
            lines=splitlines(obj.Text); blocks=obj.componentBlocks(lines);
            if ~isempty(blocks), at=blocks(end).lastRow;
            else, at=obj.lastRowOf(lines,["WIRE ","FLAG ","IOPIN ","SHEET ","Version "]); end
            obj.setLines([lines(1:at);block;lines(at+1:end)]); obj.CanvasUpdated=true;
        end
        function removeComponent(obj,designator)
            obj.beginUpdate();
            [owner,ref]=obj.resolve(designator);
            [lines,block]=owner.findBlock(ref);
            lines(block.symbolRow:block.lastRow)=[]; owner.setLines(lines);
            owner.endUpdate(string(designator),"","DeleteComponent");
        end
        function setElementModel(obj,reference,model)
            [owner,ref]=obj.resolve(reference);
            [lines,block]=owner.findBlock(ref);[~,position,rotation]=owner.symbolOf(lines,block);
            lines(block.symbolRow)=sprintf("SYMBOL %s %d %d %s",string(model),position(1),position(2),rotation);
            owner.setLines(lines);
        end

        %% Hierarchy
        function circuit=getSubcircuit(obj,reference)
            [owner,ref]=obj.resolve(reference);
            if owner~=obj, circuit=owner.getSubcircuit(ref); return, end
            [lines,block]=obj.findBlock(ref);symbol=obj.symbolOf(lines,block);
            asy=obj.findSymbol(symbol);
            info=localReadAsy(asy);
            isSub=startsWith(upper(block.reference),"X")||info.type=="BLOCK"||info.prefix=="X";
            if ~isSub, error("ltspice:SubcircuitNotFound","An associated subcircuit was not found for %s",ref); end
            if ~ismember(info.type,["CELL","BLOCK"]), error("ltspice:SymbolType","Symbol type %s not supported",info.type); end
            library=localAsyLibrary(info);
            if strlength(library)==0&&info.type=="BLOCK"
                [asyFolder,asyName]=fileparts(asy);path=fullfile(asyFolder,asyName+".asc");
                if ~isfile(path)
                    path=localSearch(asyName+".asc",[string(fileparts(obj.SourcePath)),string(pwd),obj.LibraryPaths]);
                end
                if strlength(path)==0, error("ltspice:SubcircuitNotFound","File %s.asc not found",asyName); end
                circuit=obj.subEditor(path);
            elseif strlength(library)==0
                circuit=[];
            else
                model=localAsyModel(info);
                path=localSearch(library,[string(fileparts(obj.SourcePath)),string(pwd),fullfile(obj.simulator_lib_paths,"sub"),obj.LibraryPaths]);
                if strlength(path)==0, error("ltspice:LibraryNotFound","File %s not found",library); end
                circuit=ltspice.SpiceEditor(path).getSubcircuitNamed(model);
            end
        end
        function circuit=getSubcircuitNamed(obj,name)
            % spicelib leaves this unimplemented for schematics; here the named
            % block schematic NAME.asc is found as getSubcircuit finds it.
            path=localSearch(string(name)+".asc",[string(fileparts(obj.SourcePath)),string(pwd),obj.LibraryPaths]);
            if strlength(path)==0, error("ltspice:SubcircuitNotFound","Subcircuit schematic not found: %s",name); end
            circuit=obj.subEditor(path);
        end

        %% Parameters and instructions
        function names=getAllParameterNames(obj)
            d=obj.directives(splitlines(obj.Text)); names=strings(0,1);
            for k=1:numel(d)
                if d(k).type~="!"||~startsWith(upper(d(k).text),".PARAM"), continue, end
                m=regexp(localMaskParam(d(k).text),localParamRegex('\w+'),'names');
                for j=1:numel(m), names(end+1,1)=upper(string(m(j).name)); end %#ok<AGROW>
            end
            names=sort(names);
        end
        function value=getParameter(obj,name)
            [hit]=obj.findParameter(name);
            if isempty(hit), error("ltspice:ParameterNotFound","Parameter %s not found in ASC file",name); end
            value=hit.value;
        end
        function setParameter(obj,name,value)
            if obj.UpdatePermission=="Deny", error("ltspice:PermissionDenied","Permission denied for %s",name); end
            text=localValueText(value); hit=obj.findParameter(name); lines=splitlines(obj.Text);
            if ~isempty(hit)
                d=hit.directive; t=char(d.text); newText=string(t(1:hit.start-1))+text+string(t(hit.stop+1:end));
                lines(d.row)=obj.directiveLine(d,newText); obj.setLines(lines);
                obj.endUpdate(string(name),localRecorded(value),"UpdateParameter");
            else
                obj.appendDirective(".param "+string(name)+"="+text);
                obj.endUpdate(string(name),localRecorded(value),"AddParameter");
            end
        end
        function setParameters(obj,varargin)
            [keys,raw]=localPairsOrdered(varargin);
            for k=1:numel(keys), obj.setParameter(keys(k),raw{k}); end
        end
        function addInstruction(obj,instruction)
            instruction=strtrim(string(instruction)); command=upper(extractBefore(instruction+" "," "));
            if ismember(command,obj.UniqueInstructions)
                lines=splitlines(obj.Text); d=obj.directives(lines);
                for k=1:numel(d)
                    if d(k).type~="!", continue, end
                    existing=strtrim(d(k).text); other=upper(extractBefore(existing+" "," "));
                    if ismember(other,obj.UniqueInstructions)
                        obj.beginUpdate(); lines(d(k).row)=obj.directiveLine(d(k),instruction); obj.setLines(lines);
                        obj.endUpdate("INSTRUCTION",existing,"DeleteInstruction");
                        obj.endUpdate("INSTRUCTION",instruction,"AddInstruction");
                        return
                    end
                end
            elseif startsWith(command,".PARAM")
                error("ltspice:UseSetParameter",'The .PARAM instruction should be added using the "set_parameter" method');
            end
            obj.beginUpdate(); obj.appendDirective(instruction);
            obj.endUpdate("INSTRUCTION",instruction,"AddInstruction");
        end
        function addInstructions(obj,varargin)
            for k=1:numel(varargin), obj.addInstruction(string(varargin{k})); end
        end
        function removed=removeInstruction(obj,instruction)
            lines=splitlines(obj.Text); d=obj.directives(lines); removed=false;
            for k=1:numel(d)
                if d(k).type~="!", continue, end
                if contains(d(k).text,string(instruction))
                    obj.beginUpdate(); lines(d(k).row)=[]; obj.setLines(lines);
                    obj.endUpdate("INSTRUCTION",d(k).text,"DeleteInstruction"); removed=true; return
                end
            end
        end
        function removed=removeXInstruction(obj,pattern)
            lines=splitlines(obj.Text); d=obj.directives(lines); drop=false(size(lines)); texts=strings(0,1);
            for k=1:numel(d)
                if d(k).type~="!", continue, end
                if ~isempty(regexp(d(k).text,"^(?:"+string(pattern)+")",'once','ignorecase'))
                    drop(d(k).row)=true; texts(end+1)=d(k).text; %#ok<AGROW>
                end
            end
            removed=any(drop);
            if removed
                obj.beginUpdate(); lines(drop)=[]; obj.setLines(lines);
                for k=1:numel(texts), obj.endUpdate("INSTRUCTION",texts(k),"DeleteInstruction"); end
                obj.CanvasUpdated=true;
            end
        end

        %% Drawing
        function addWire(obj,p1,p2)
            % Not part of spicelib's public surface; adds one WIRE segment.
            lines=splitlines(obj.Text); at=obj.lastRowOf(lines,["WIRE ","SHEET ","Version "]);
            wire=sprintf("WIRE %d %d %d %d",round(p1(1)),round(p1(2)),round(p2(1)),round(p2(2)));
            obj.setLines([lines(1:at);wire;lines(at+1:end)]); obj.CanvasUpdated=true;
        end
        function scale(obj,offsetX,offsetY,scaleX,scaleY,roundFun)
            % new = round_fun(old*scale + offset); round_fun defaults to truncation, as spicelib's int().
            if nargin<6||isempty(roundFun), roundFun=@fix; end
            map=@(v,isX) roundFun(v*(isX*scaleX+(~isX)*scaleY)+(isX*offsetX+(~isX)*offsetY));
            lines=splitlines(obj.Text);
            for k=1:numel(lines)
                parts=split(strtrim(lines(k)))'; if isempty(parts)||parts(1)=="", continue, end
                switch parts(1)
                    case "SYMBOL", idx=numel(parts)-2:numel(parts)-1;
                    case "WIRE", idx=2:5;
                    case {"FLAG","IOPIN"}, idx=2:3;
                    case "TEXT"
                        t=regexp(lines(k),'^(TEXT\s+)(-?\d+)(\s+)(-?\d+)(.*)$','tokens','once','ignorecase');
                        if isempty(t), continue, end
                        lines(k)=t(1)+string(map(str2double(t(2)),true))+t(3)+string(map(str2double(t(4)),false))+t(5); continue
                    case {"LINE","RECTANGLE","CIRCLE"}, idx=3:6;
                    case "ARC", idx=3:10;
                    otherwise, continue
                end
                for q=idx
                    isX=mod(q-idx(1),2)==0; parts(q)=string(map(str2double(parts(q)),isX));
                end
                lines(k)=join(parts," ");
            end
            obj.setLines(lines); obj.CanvasUpdated=true;
        end

        %% Files and paths
        function copyFrom(obj,other)
            obj.Text=other.Text; obj.LineEnding=other.LineEnding; obj.NetlistUpdates=other.NetlistUpdates; obj.CanvasUpdated=other.CanvasUpdated;
        end
        function answer=resetNetlist(obj)
            obj.loadText(false); answer=true;
        end
        function saveNetlist(obj,path)
            path=string(path);[folder,name,extension]=fileparts(path);
            if ismember(lower(extension),[".net",".cir"]), error("ltspice:UseCreateNetlist","Use the `LTspice.create_netlist()` method instead"); end
            if lower(extension)~=".asc", path=fullfile(folder,name+".asc"); end
            obj.writeFile(path);
            if ~isempty(obj.SubEditors)
                editors=values(obj.SubEditors);
                for k=1:numel(editors), if editors{k}.updated(), editors{k}.saveAs(editors{k}.SourcePath); end, end
            end
        end
        function saveAs(obj,path)
            path=string(path);[folder,name,extension]=fileparts(path);
            if lower(extension)~=".asc", path=fullfile(folder,name+".asc"); end
            obj.SourcePath=path; obj.saveNetlist(path);
        end
        function writeNetlist(obj,path), obj.saveNetlist(path); end
        function setCustomLibraryPaths(obj,varargin)
            paths=strings(1,0);
            for k=1:numel(varargin)
                for p=reshape(string(varargin{k}),1,[])
                    if startsWith(p,"~"), if ispc, home=string(getenv("USERPROFILE")); else, home=string(getenv("HOME")); end, p=home+extractAfter(p,1); end
                    if isfolder(p), paths(end+1)=p; else, warning("ltspice:LibraryPath","Cannot add path '%s' to the custom library path list, as it does not exist",p); end %#ok<AGROW>
                end
            end
            obj.LibraryPaths=paths;
        end
        function addLibraryPaths(obj,varargin), obj.setCustomLibraryPaths(varargin{:}); end
        function prepareForSimulator(obj,simulator)
            if nargin<2||isempty(simulator), error("ltspice:SimulatorRequired","prepare_for_simulator requires a simulator"); end
            if isstring(simulator)||ischar(simulator), paths=feval(string(simulator)+".getDefaultLibraryPaths");
            elseif isstruct(simulator), paths=ltspice.LTspice.getDefaultLibraryPaths();
            else, paths=simulator.getDefaultLibraryPaths(); end
            obj.SimulatorPaths=reshape(string(paths),1,[]);
        end

        %% spicelib spelling aliases
        function x=begin_update(obj),x=obj.beginUpdate();end
        function end_update(obj,varargin),obj.endUpdate(varargin{:});end
        function x=is_read_only(obj),x=obj.isReadOnly();end
        function x=get_components(obj,varargin),x=obj.getComponents(varargin{:});end
        function x=get_component(obj,varargin),x=obj.getComponent(varargin{:});end
        function x=get_component_value(obj,varargin),x=obj.getComponentValue(varargin{:});end
        function set_component_value(obj,varargin),obj.setComponentValue(varargin{:});end
        function set_component_values(obj,varargin),obj.setComponentValues(varargin{:});end
        function x=get_component_floatvalue(obj,varargin),x=obj.getComponentFloatValue(varargin{:});end
        function x=get_component_attribute(obj,varargin),x=obj.getComponentAttribute(varargin{:});end
        function set_component_attribute(obj,varargin),obj.setComponentAttribute(varargin{:});end
        function x=get_component_parameters(obj,varargin),x=obj.getComponentParameters(varargin{:});end
        function set_component_parameters(obj,varargin),obj.setComponentParameters(varargin{:});end
        function x=get_component_nodes(obj,varargin),x=obj.getComponentNodes(varargin{:});end
        function [p,r]=get_component_position(obj,varargin),[p,r]=obj.getComponentPosition(varargin{:});end
        function set_component_position(obj,varargin),obj.setComponentPosition(varargin{:});end
        function add_component(obj,varargin),obj.addComponent(varargin{:});end
        function remove_component(obj,varargin),obj.removeComponent(varargin{:});end
        function set_element_model(obj,varargin),obj.setElementModel(varargin{:});end
        function x=get_subcircuit(obj,varargin),x=obj.getSubcircuit(varargin{:});end
        function x=get_subcircuit_named(obj,varargin),x=obj.getSubcircuitNamed(varargin{:});end
        function x=get_all_parameter_names(obj),x=obj.getAllParameterNames();end
        function x=get_parameter(obj,varargin),x=obj.getParameter(varargin{:});end
        function set_parameter(obj,varargin),obj.setParameter(varargin{:});end
        function set_parameters(obj,varargin),obj.setParameters(varargin{:});end
        function add_instruction(obj,varargin),obj.addInstruction(varargin{:});end
        function add_instructions(obj,varargin),obj.addInstructions(varargin{:});end
        function x=remove_instruction(obj,varargin),x=obj.removeInstruction(varargin{:});end
        function x=remove_Xinstruction(obj,varargin),x=obj.removeXInstruction(varargin{:});end
        function copy_from(obj,varargin),obj.copyFrom(varargin{:});end
        function x=reset_netlist(obj),x=obj.resetNetlist();end
        function save_netlist(obj,varargin),obj.saveNetlist(varargin{:});end
        function save_as(obj,varargin),obj.saveAs(varargin{:});end
        function write_netlist(obj,varargin),obj.writeNetlist(varargin{:});end
        function set_custom_library_paths(obj,varargin),obj.setCustomLibraryPaths(varargin{:});end
        function add_library_paths(obj,varargin),obj.addLibraryPaths(varargin{:});end
        function prepare_for_simulator(obj,varargin),obj.prepareForSimulator(varargin{:});end
    end
    methods (Access=private)
        function loadText(obj,detect)
            f=fopen(obj.SourcePath,'r'); if f<0, error("ltspice:Read","Cannot read %s",obj.SourcePath); end
            c=onCleanup(@()fclose(f)); bytes=fread(f,inf,'*uint8')'; clear c
            obj.HasBom=false;
            if detect
                if numel(bytes)>=2&&bytes(1)==255&&bytes(2)==254, obj.Encoding="UTF-16LE";
                elseif numel(bytes)>=2&&bytes(2)==0, obj.Encoding="UTF-16LE";
                elseif numel(bytes)>=3&&all(bytes(1:3)==[239 187 191]), obj.Encoding="UTF-8";
                else
                    obj.Encoding="UTF-8";
                    if any(native2unicode(bytes,'UTF-8')==char(65533)), obj.Encoding="windows-1252"; end
                end
            end
            if obj.Encoding=="UTF-16LE"&&numel(bytes)>=2&&bytes(1)==255&&bytes(2)==254, bytes=bytes(3:end); obj.HasBom=true; end
            if obj.Encoding=="UTF-8"&&numel(bytes)>=3&&all(bytes(1:3)==[239 187 191]), bytes=bytes(4:end); obj.HasBom=true; end
            raw=native2unicode(bytes,char(obj.Encoding));
            first=regexp(raw,'^\s*\S+','match','once');
            if isempty(first)||~strcmpi(first,'Version'), error("ltspice:SchematicRequired","%s does not start with 'Version'",obj.SourcePath); end
            obj.Text=string(raw); obj.LineEnding=localLineEnding(raw);
            obj.NetlistUpdates=struct('Name',{},'Value',{},'Type',{}); obj.CanvasUpdated=false;
            obj.SubEditors=containers.Map('KeyType','char','ValueType','any');
            obj.UpdatePermission="Inform";
        end
        function writeFile(obj,path)
            folder=fileparts(path); if strlength(folder)>0&&~isfolder(folder), mkdir(folder); end
            bytes=unicode2native(char(obj.Text),char(obj.Encoding));
            if obj.HasBom
                if obj.Encoding=="UTF-16LE", bytes=[uint8([255 254]),bytes]; else, bytes=[uint8([239 187 191]),bytes]; end
            end
            f=fopen(path,'w'); if f<0, error("ltspice:Write","Cannot write %s",path); end
            c=onCleanup(@()fclose(f)); fwrite(f,bytes,'uint8'); clear c
        end
        function setLines(obj,lines), obj.Text=join(lines,obj.LineEnding); end
        function addUpdate(obj,name,value,type)
            name=string(name); value=localRecorded(value); type=string(type);
            for k=1:numel(obj.NetlistUpdates)
                u=obj.NetlistUpdates(k);
                if u.Name==name&&(name~="INSTRUCTION"||u.Value==value)&&(u.Type==type||type=="InvalidUpdate")
                    if type~="InvalidUpdate", obj.NetlistUpdates(k).Type=type; end
                    obj.NetlistUpdates(k).Value=value; return
                end
            end
            obj.NetlistUpdates(end+1)=struct('Name',name,'Value',value,'Type',type);
        end
        function requirePermission(obj,ref)
            if obj.UpdatePermission=="Deny", error("ltspice:PermissionDenied","Update of component %s denied",ref); end
        end
        function [owner,ref]=resolve(obj,reference)
            reference=string(reference);
            if contains(reference,":")
                owner=obj.getSubcircuit(extractBefore(reference,":")); ref=extractAfter(reference,":");
                if isempty(owner)||~isa(owner,'ltspice.SchematicEditor')
                    error("ltspice:SubcircuitNotEditable","%s is not a schematic block that can be edited through %s",extractBefore(reference,":"),reference);
                end
            else
                owner=obj; ref=reference;
            end
        end
        function editor=subEditor(obj,path)
            info=dir(path); key=char(lower(string(fullfile(info(1).folder,info(1).name))));
            if isKey(obj.SubEditors,key), editor=obj.SubEditors(key); return, end
            editor=ltspice.AscEditor(path);
            if ~isempty(obj.LibraryPaths), editor.setCustomLibraryPaths(obj.LibraryPaths); end
            if ~isempty(obj.SimulatorPaths), editor.SimulatorPaths=obj.SimulatorPaths; end
            obj.SubEditors(key)=editor;
        end
        function path=findSymbol(obj,symbol)
            filename=replace(symbol,"\ "," ")+".asy"; filename=replace(filename,"\\","\");
            cache=ltspice.SchematicEditor.symbolCache();
            if isKey(cache,char(filename))&&isfile(cache(char(filename))), path=string(cache(char(filename))); return, end
            path=localSearch(filename,[string(fileparts(obj.SourcePath)),string(pwd),fullfile(obj.simulator_lib_paths,"sym"),obj.LibraryPaths]);
            if strlength(path)==0, error("ltspice:SymbolNotFound","File %s not found",filename); end
            cache(char(filename))=char(path); %#ok<NASGU>
        end
        function blocks=componentBlocks(~,lines)
            blocks=struct('reference',{},'symbolRow',{},'lastRow',{}); k=1; n=numel(lines);
            while k<=n
                if startsWith(lines(k),"SYMBOL ")
                    last=k; ref="";
                    while last<n&&(startsWith(lines(last+1),"WINDOW ")||startsWith(lines(last+1),"SYMATTR "))
                        last=last+1; t=regexp(lines(last),'^SYMATTR\s+InstName\s+(.*)$','tokens','once');
                        if ~isempty(t), ref=strtrim(t(1)); end
                    end
                    blocks(end+1)=struct('reference',ref,'symbolRow',k,'lastRow',last); %#ok<AGROW>
                    k=last+1;
                else
                    k=k+1;
                end
            end
        end
        function [lines,block]=findBlock(obj,reference), [lines,block]=obj.findBlockIn(splitlines(obj.Text),reference); end
        function [lines,block]=findBlockIn(obj,lines,reference)
            blocks=obj.componentBlocks(lines); hit=find(strcmpi([blocks.reference],string(reference)));
            if isempty(hit), error("ltspice:ComponentNotFound","Component %s not found in Schematic file",reference); end
            if numel(hit)>1, error("ltspice:AmbiguousComponent","Component reference occurs more than once: %s",reference); end
            block=blocks(hit);
        end
        function [names,values]=attributes(~,lines,block)
            names=strings(1,0); values=strings(1,0);
            for r=block.symbolRow+1:block.lastRow
                t=regexp(lines(r),'^SYMATTR\s+(\S+)\s?(.*)$','tokens','once');
                if isempty(t)||t(1)=="InstName", continue, end
                names(end+1)=t(1); values(end+1)=strtrim(t(2)); %#ok<AGROW>
            end
        end
        function lines=setAttributeRow(~,lines,block,name,value)
            rows=block.symbolRow+1:block.lastRow; hit=[];last=block.lastRow;
            for r=rows
                t=regexp(lines(r),'^SYMATTR\s+(\S+)','tokens','once');
                if ~isempty(t)&&t(1)==name, hit=r; break, end
            end
            if isempty(hit), lines=[lines(1:last);"SYMATTR "+name+" "+value;lines(last+1:end)];
            else, lines(hit)="SYMATTR "+name+" "+value; end
        end
        function lines=removeAttributeRow(~,lines,block,name)
            for r=block.symbolRow+1:block.lastRow
                t=regexp(lines(r),'^SYMATTR\s+(\S+)','tokens','once');
                if ~isempty(t)&&t(1)==name, lines(r)=[]; return, end
            end
        end
        function [symbol,position,rotation]=symbolOf(~,lines,block)
            parts=split(strtrim(lines(block.symbolRow)))';
            symbol=join(parts(2:end-3)," "); position=[str2double(parts(end-2)),str2double(parts(end-1))]; rotation=parts(end);
        end
        function d=directives(~,lines)
            d=struct('row',{},'x',{},'y',{},'align',{},'size',{},'type',{},'text',{});
            for r=1:numel(lines)
                t=regexp(lines(r),'^TEXT (-?\d+)\s+(-?\d+)\s+(V?(?:Left|Right|Top|Bottom|Center|Invisible))\s(\d+)\s*([!;])(.*)$','tokens','once','ignorecase');
                if isempty(t), continue, end
                d(end+1)=struct('row',r,'x',str2double(t(1)),'y',str2double(t(2)),'align',t(3),'size',str2double(t(4)),'type',t(5),'text',strtrim(t(6))); %#ok<AGROW>
            end
        end
        function line=directiveLine(~,d,text), line=sprintf("TEXT %d %d %s %d %s%s",d.x,d.y,d.align,d.size,d.type,text); end
        function hit=findParameter(obj,name)
            hit=[]; d=obj.directives(splitlines(obj.Text));
            for k=1:numel(d)
                if d(k).type~="!"||~startsWith(upper(d(k).text),".PARAM"), continue, end
                masked=localMaskParam(d(k).text);
                [m,startIndex]=regexp(masked,localParamRegex('\w+'),'names','start');
                [~,tokenExtents]=regexp(masked,localParamRegex('\w+'),'names','tokenExtents');
                for j=1:numel(m)
                    if strcmpi(m(j).name,string(name))
                        extents=tokenExtents{j}; hit=struct('directive',d(k),'value',string(m(j).value),'start',extents(2,1),'stop',extents(2,2),'at',startIndex(j)); return
                    end
                end
            end
        end
        function appendDirective(obj,text)
            lines=splitlines(obj.Text); [x,y]=obj.textSpace(lines);
            d=obj.directives(lines);
            if ~isempty(d), at=d(end).row;
            else
                blocks=obj.componentBlocks(lines);
                if ~isempty(blocks), at=blocks(end).lastRow; else, at=obj.lastRowOf(lines,["WIRE ","FLAG ","IOPIN ","SHEET ","Version "]); end
            end
            obj.setLines([lines(1:at);sprintf("TEXT %d %d Left 2 !%s",x,y,text);lines(at+1:end)]); obj.CanvasUpdated=true;
        end
        function [x,y]=textSpace(obj,lines)
            minX=100000; maxX=-100000; minY=100000; maxY=-100000; %#ok<NASGU>
            sheet=regexp(lines,'^SHEET\s+\S+\s+(-?\d+)\s+(-?\d+)','tokens','once'); sheet=sheet(~cellfun(@isempty,sheet));
            if ~isempty(sheet), minX=min(minX,str2double(sheet{1}(1))); minY=min(minY,str2double(sheet{1}(2))); end %#ok<NASGU>
            points=zeros(0,2);
            for r=1:numel(lines)
                parts=split(strtrim(lines(r)))';
                switch parts(1)
                    case "WIRE", points=[points;str2double(parts(2:3));str2double(parts(4:5))]; %#ok<AGROW>
                    case "FLAG", points=[points;str2double(parts(2:3))]; %#ok<AGROW>
                    case "SYMBOL", points=[points;str2double(parts(end-2:end-1))]; %#ok<AGROW>
                end
            end
            d=obj.directives(lines); points=[points;[[d.x]',[d.y]']];
            if ~isempty(points), minX=min([minX;points(:,1)]); maxY=max([maxY;points(:,2)]); end
            x=minX; y=maxY+24;
        end
        function at=lastRowOf(~,lines,prefixes)
            at=0;
            for r=1:numel(lines), if any(startsWith(lines(r),prefixes)), at=r; end, end
            if at==0
                at=numel(lines); if at>0&&lines(end)=="", at=at-1; end
            end
        end
    end
    methods (Static,Access=private)
        function cache=symbolCache()
            persistent store
            if isempty(store), store=containers.Map('KeyType','char','ValueType','char'); end
            cache=store;
        end
    end
end
function text=localValueText(value)
if isnumeric(value)&&isscalar(value)&&isfinite(value)
    text=localFormatEng(double(value));
elseif (isstring(value)&&isscalar(value))||(ischar(value)&&(isrow(value)||isempty(value)))
    text=string(value);
else
    error("ltspice:Value","Value must be finite scalar or text.");
end
end
function text=localFormatEng(value)
% spicelib format_eng: %g of the mantissa with an SI suffix.
if value==0, text=string(sprintf('%g',value)); return, end
e=floor(log(abs(value))/log(1000));
suffixes=struct('m1',"m",'m2',"u",'m3',"n",'m4',"p",'m5',"f",'p1',"k",'p2',"Meg",'p3',"g",'p4',"t");
if e==0, text=string(sprintf('%g',value)); return, end
if e<0, key="m"+(-e); else, key="p"+e; end
if e<-5||e>4, text=string(sprintf('%E',value)); return, end
text=string(sprintf('%g',value*1000^(-e)))+suffixes.(key);
end
function value=localRecorded(value)
if isempty(value)&&~(isstring(value)&&isscalar(value)), value=""; return, end
if isnumeric(value), value=localShortest(double(value)); else, value=string(value); end
if ismissing(value), value=""; end
end
function text=localShortest(value)
% Shortest %g text that reads back as the same double.
for digits=15:17
    text=string(sprintf('%.*g',digits,value));
    if str2double(text)==value, return, end
end
end
function text=localMaskParam(text)
% Blank the ".param" keyword (same length, so offsets stay) so that it is not
% read as a parameter named "param"; spicelib does read it so, and then loses
% the first parameter when its name starts with e or E.
t=regexp(text,'^\s*\.param','match','once','ignorecase');
if ~isempty(t), text=string(blanks(strlength(t)))+extractAfter(text,strlength(t)); end
end
function pattern=localParamRegex(name)
pattern=['(?<name>',name,')\s*[= ]\s*(?<value>\{[^}]*\}|"[^"]*"|[\d\.\+\-Ee]+[a-zA-Z%]*)'];
end
function [names,values]=localParamPairs(text)
m=regexp(text,localParamRegex('\w+'),'names'); names=strings(1,numel(m)); values=strings(1,numel(m));
for k=1:numel(m), names(k)=m(k).name; values(k)=m(k).value; end
end
function text=localJoinPairs(names,values)
if isempty(names), text=""; return, end
text=join(names+"="+values," ");
end
function value=localTryConvert(text)
% spicelib try_convert_value: int, then float, else the text.
s=strtrim(text);
if ~isempty(regexp(s,'^[+-]?\d+$','once')), value=str2double(s);
elseif ~isempty(regexp(s,'^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$','once'))||any(strcmpi(s,["inf","+inf","-inf","nan","infinity","-infinity"])), value=str2double(s);
else, value=text; end
end
function value=localScanEng(text)
s=lower(strtrim(char(text)));
t=regexp(s,'^([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)(meg|[tgkmunpf])?','tokens','once');
if isempty(t), error("ltspice:ValueNotNumeric","Cannot convert '%s' to a number",text); end
value=str2double(t{1}); factor=struct('t',1e12,'g',1e9,'meg',1e6,'k',1e3,'m',1e-3,'u',1e-6,'n',1e-9,'p',1e-12,'f',1e-15);
if numel(t)>1&&~isempty(t{2}), value=value*factor.(t{2}); end
end
function s=localPairs(args)
[keys,raw]=localPairsOrdered(args); s=struct();
for k=1:numel(keys), s.(matlab.lang.makeValidName(keys(k)))=raw{k}; end
end
function [keys,raw]=localPairsOrdered(args)
if isscalar(args)&&isstruct(args{1})
    f=fieldnames(args{1}); keys=string(f)'; raw=cellfun(@(n)args{1}.(n),f,'UniformOutput',false)';
else
    if mod(numel(args),2)~=0, error("ltspice:Pairs","Expected a struct or name/value pairs."); end
    keys=string(args(1:2:end)); raw=args(2:2:end);
end
end
function path=localSearch(filename,containers)
% Case-insensitive search through each container and its subfolders, in order.
path=""; [sub,name,ext]=fileparts(filename); target=name+ext;
for container=containers
    if strlength(container)==0||~isfolder(container), continue, end
    root=container; if strlength(sub)>0, root=fullfile(container,sub); end
    if ~isfolder(root), continue, end
    direct=fullfile(root,target);
    if isfile(direct), path=string(direct); return, end
    found=dir(fullfile(root,"**",target));
    found=found(~[found.isdir]&strcmpi(string({found.name}),target));
    if ~isempty(found), path=string(fullfile(found(1).folder,found(1).name)); return, end
end
end
function info=localReadAsy(path)
text=string(fileread(path)); lines=splitlines(text);
info=struct('type',"",'prefix',"",'attributes',struct('Name',{},'Value',{}));
for k=1:numel(lines)
    line=strtrim(lines(k));
    if startsWith(line,"SymbolType "), info.type=upper(strtrim(extractAfter(line,"SymbolType ")));
    elseif startsWith(line,"SYMATTR ")
        t=regexp(line,'^SYMATTR\s+(\S+)\s?(.*)$','tokens','once');
        info.attributes(end+1)=struct('Name',t(1),'Value',strtrim(t(2)));
        if t(1)=="Prefix", info.prefix=upper(strtrim(t(2))); end
    end
end
end
function library=localAsyLibrary(info)
library=""; names=string([info.attributes.Name]); values=string([info.attributes.Value]); if isempty(names), names=strings(1,0); values=strings(1,0); end
for attr=["ModelFile","SpiceModel","SpiceLine","SpiceLine2","Def_Sub","Value","Value2"]
    hit=find(names==attr,1);
    if ~isempty(hit)&&endsWith(lower(values(hit)),[".lib",".sub",".cir",".txt"]), library=values(hit); return, end
end
hit=find(names=="SpiceModel",1); if ~isempty(hit), library=values(hit); end
end
function model=localAsyModel(info)
names=string([info.attributes.Name]); values=string([info.attributes.Value]); if isempty(names), names=strings(1,0); values=strings(1,0); end
for attr=["Value","SpiceModel","Value2","ModelFile","SpiceLine","SpiceLine2","Def_Sub"]
    hit=find(names==attr,1); if ~isempty(hit), model=values(hit); return, end
end
error("ltspice:ValueNotFound","No Value or Value2 attribute found");
end
function ending=localLineEnding(raw),if contains(raw,sprintf('\r\n')),ending=string(sprintf('\r\n'));elseif contains(raw,sprintf('\r')),ending=string(sprintf('\r'));else,ending=string(newline);end,end
function localDelete(path,output),if isfile(path),delete(path);end,if isfolder(output),rmdir(output,"s");end,end
