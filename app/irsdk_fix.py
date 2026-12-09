"""Workaround fuer pyirsdk 1.3.5: DriverInfo crasht bei leeren Namen.

iRacing liefert in manchen Sessions (z. B. der KI-Kalibrier-Testfahrt) Eintraege
mit leerem Namen (`UserName: ""`). pyirsdks Namens-Quoting macht daraus
`m.group(2) or m.group(3)` -> `'' or None` -> None, und das anschliessende
re.sub wirft TypeError. Damit stirbt JEDER `ir["DriverInfo"]`-Zugriff, und
Relative/Standings bleiben leer, obwohl die Session laeuft.

Der Import dieses Moduls ersetzt IRSDK._parse_yaml durch eine Kopie mit
korrektem None-Handling. Beim Upgrade von pyirsdk pruefen, ob der Fix oben im
Original angekommen ist, und dieses Modul dann entfernen.
"""

import re

import irsdk


def _parse_yaml_fixed(self, key, session_data):
    session_info_update = self.last_session_info_update
    data_binary = self._get_session_info_binary(key)

    if not data_binary:
        if 'data_last' in session_data:
            return session_data['data_last']
        return None

    if 'data_binary' in session_data and data_binary == session_data['data_binary'] and 'data_last' in session_data:
        session_data['data'] = session_data['data_last']
        return session_data['data']
    session_data['data_binary'] = data_binary

    yaml_src = re.sub(
        irsdk.YamlReader.NON_PRINTABLE, '',
        data_binary.translate(irsdk.YAML_TRANSLATER).rstrip(b'\x00').decode(irsdk.YAML_CODE_PAGE))
    if key == 'DriverInfo':
        def name_replace(m):
            # Fix gegenueber dem Original: group(2) kann der leere String
            # sein ("UserName: \"\"") — `or` wuerde dann auf group(3)=None
            # durchfallen.
            val = m.group(2) if m.group(2) is not None else m.group(3)
            return m.group(1) + '"%s"' % re.sub(r'(["\\])', r'\\\1', val or '')
        yaml_src = re.sub(
            r'((?:DriverSetupName|UserName|TeamName|AbbrevName|Initials): )(?:"(.*)"$|(.+))',
            name_replace, yaml_src, flags=re.M)
    yaml_src = re.sub(r'(\w+: )(,.*)', r'\1"\2"', yaml_src)
    result = irsdk.yaml.load(yaml_src, Loader=irsdk.CustomYamlSafeLoader)
    if result and (not self.parse_yaml_async or self.last_session_info_update == session_info_update):
        session_data['data'] = result[key]
        if session_data['data']:
            session_data['update'] = session_info_update
        elif 'data_last' in session_data:
            session_data['data'] = session_data['data_last']


if irsdk.VERSION == '1.3.5':
    irsdk.IRSDK._parse_yaml = _parse_yaml_fixed
