import json
from . import common
class MayaAsciiError(ValueError):
    pass
class MayaAsciiParserBase(common.MayaParserBase):
    def __init__(self):
        self.__command_handlers = {
            "requires": self._exec_requires,
            "fileInfo": self._exec_file_info,
            "file": self._exec_file,
            "createNode": self._exec_create_node,
            "setAttr": self._exec_set_attr,
        }
    def on_comment(self, value):
        pass
    def register_handler(self, command, handler):
        self.__command_handlers[command] = handler
    def exec_command(self, command, args):
        handler = self.__command_handlers.get(command, None)
        if handler is not None:
            handler(args)
    def has_command(self, command):
        return command in self.__command_handlers
    def _exec_requires(self, args):
        if args[0] == "maya":
            self.on_requires_maya(args[1])
        else:
            self.on_requires_plugin(args[0], args[1])
    def _exec_file_info(self, args):
        self.on_file_info(args[0], args[1])
    def _exec_file(self, args):
        reference = False
        reference_depth_info = None
        namespace = None
        defer_reference = False
        reference_node = None
        argptr = 0
        while argptr < len(args):
            arg = args[argptr]
            if arg in ("-r", "--reference"):
                reference = True
                argptr += 1
            elif arg in ("-rdi", "--referenceDepthInfo"):
                reference_depth_info = int(args[argptr + 1])
                argptr += 2
            elif arg in ("-ns", "--namespace"):
                namespace = args[argptr + 1]
                argptr += 2
            elif arg in ("-dr", "--deferReference"):
                defer_reference = bool(int(args[argptr + 1]))
                argptr += 2
            elif arg in ("-rfn", "--referenceNode"):
                reference_node = args[argptr + 1]
                argptr += 2
            elif arg in ('-op'):
                argptr += 2
            else:
                break
        if argptr < len(args):
            path = args[argptr]
            self.on_file_reference(path)
    def _exec_create_node(self, args):
        nodetype = args[0]
        name = None
        parent = None
        argptr = 1
        while argptr < len(args):
            arg = args[argptr]
            if arg in ("-n", "--name"):
                name = args[argptr + 1]
                argptr += 2
            elif arg in ("-p", "--parent"):
                parent = args[argptr + 1]
                argptr += 2
            elif arg in ("-s", "--shared"):
                argptr += 1
            else:
                raise MayaAsciiError("Unexpected argument: %s" % arg)
        self.on_create_node(nodetype, name, parent)
    def _exec_set_attr(self, args):
        name = args.pop(0)[1:]
        attrtype = None
        value = None
        argptr = 1
        while argptr < len(args):
            arg = args[argptr]
            if arg in ("-type", "--type"):
                attrtype = args[argptr + 1]
                value = args[argptr + 2:]
                argptr += 2
            else:
                # FIXME this is a catch-all; explicitly support flags
                argptr += 1
        if not value:
            value = args[-1]
        if not attrtype:
            types = {
                str: "string",
                float: "double",
                int: "integer"
            }
            try:
                attrtype = types[type(json.loads(value))]
            except KeyError:
                attrtype = "string"
            except ValueError:
                attrtype = types.get(type(value), "string")
        self.on_set_attr(name, value, attrtype)
class MayaAsciiParser(MayaAsciiParserBase):
    def __init__(self, stream):
        super(MayaAsciiParser, self).__init__()
        self.__stream = stream
    def parse(self):
        while self.__parse_next_command():
            pass
    def __parse_next_command(self):
        lines = []
        line = self.__stream.readline()
        while True:
            if not line:
                break
            elif line.startswith("//"):
                self.on_comment(line[2:].strip())
            else:
                line = line.rstrip("\r\n")
                if line and line.endswith(";"):
                    lines.append(line[:-1])
                    break
                elif line:
                    lines.append(line)
            line = self.__stream.readline()
        if lines:
            self.__parse_command_lines(lines)
            return True
        return False
    def __parse_command_lines(self, lines):
        command, _, lines[0] = lines[0].partition(" ")
        command = command.lstrip()
        if self.has_command(command):
            args = []
            for line in lines:
                while True:
                    line = line.strip()
                    if not line:
                        break
                    if line[0] in "'\"":
                        string_delim = line[0]
                        escaped = False
                        string_end = len(line)
                        for i in range(1, len(line)):
                            if not escaped and line[i] == string_delim:
                                string_end = i
                                break
                            elif not escaped and line[i] == "\\":
                                escaped = True
                            else:
                                escaped = False
                        arg, line = line[1:string_end], line[string_end + 1:]
                    else:
                        arg, _, line = line.partition(" ")
                    args.append(arg)
            self.exec_command(command, args)