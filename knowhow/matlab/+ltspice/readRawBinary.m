function data = readRawBinary(rawFile)
%READRAWBINARY Read a binary RAW file (all plots); see ltspice.readRaw.
arguments, rawFile (1,1) string {mustBeFile}, end
data=ltspice.readRaw(rawFile);
if data.raw_type~="binary:", error("ltspice:RawFormat","Not a binary RAW file: %s",rawFile); end
end
