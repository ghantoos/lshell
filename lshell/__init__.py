#
#  Limited command Shell (lshell)
#
#  Copyright (C) 2008-2024 Ignace Mouzannar <ghantoos@ghantoos.org>
#
#  This file is part of lshell
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""lshell, a restricted login shell."""

import os

# Readline reads its settings when it is loaded. Those of the user can name any file, and
# readline shows the lines that it does not understand: only use those of the system.
os.environ["INPUTRC"] = "/etc/inputrc"
