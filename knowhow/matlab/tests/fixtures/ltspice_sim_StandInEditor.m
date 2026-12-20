classdef ltspice_sim_StandInEditor < handle
    % Stand-in for an editor in test_spicelib_simulation: the part of the
    % editor contract SimRunner uses (circuit_file, NetlistUpdates,
    % saveNetlist), with only R1's value editable.
    properties
        circuit_file (1,1) string
        NetlistUpdates = struct('Name',{},'Value',{},'Type',{})
    end
    properties (Access=private)
        Text (1,1) string
    end
    methods
        function obj=ltspice_sim_StandInEditor(path)
            obj.circuit_file=path; obj.Text=string(fileread(path));
        end
        function setR1(obj,value)
            obj.Text=regexprep(obj.Text,'(?m)^R1 (\S+) (\S+) \S+',"R1 $1 $2 "+value,'once');
            obj.NetlistUpdates=struct('Name',"R1",'Value',string(value),'Type',"UpdateComponentValue");
        end
        function saveNetlist(obj,path)
            f=fopen(path,'w'); fprintf(f,'%s',obj.Text); fclose(f);
        end
    end
end
