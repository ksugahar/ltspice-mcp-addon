function data = readRawAscii(rawFile)
%READRAWASCII Read an ASCII ("Values:") RAW file (all plots); see ltspice.readRaw.
arguments, rawFile (1,1) string {mustBeFile}, end
data=ltspice.readRaw(rawFile);
if data.raw_type~="values:", error("ltspice:RawFormat","Not an ASCII RAW file: %s",rawFile); end
end
