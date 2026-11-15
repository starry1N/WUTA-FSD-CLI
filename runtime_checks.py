"""Display the existing shell launcher's verification; never invent extra readiness."""
from collections import OrderedDict
from pathlib import Path
import re
import json
import time
from processes import matches

SOURCE = Path(__file__).resolve().parents[1] / 'start_full_fsd.sh'
PROCESS_NAMES = ('zlg_can', 'chcnav', 'map_to_odom', 'base_to_zed', 'perception_drivers', 'perception', 'ekf',
                 'localization_manager', 'cone_map_builder', 'boundary_detector',
                 'path_generator', 'controller', 'can_interface', 'mission_manager', 'visualization')
FULL_ONLY = {'map_to_odom', 'base_to_zed', 'ekf', 'localization_manager', 'cone_map_builder',
             'boundary_detector', 'path_generator', 'controller', 'can_interface', 'mission_manager'}
TOPICS = ('M1 激光雷达数据', 'ZED 相机图像', '华测惯导输出', '检测融合输出', '定位输出', '任务状态广播')
BUILDS = {'华测构建': '华测驱动与消息包构建完成', 'FSD构建': 'FSD 算法包构建完成',
          '可视化构建': 'fsd-visualization-code 可视化与安全图像插件构建完成'}


class RuntimeChecks:
    def __init__(self, options):
        labels = dict(re.findall(r"^\s*(\w+)\) echo '([^']+)' ;;", SOURCE.read_text(encoding='utf-8'), re.M))
        self.labels = {name: labels.get(name, name) for name in PROCESS_NAMES}
        self.rows = OrderedDict()
        self.options = options
        self.begun = False
        self.cone_recorder_error = ''
        self.add('sudo', '权限', 'sudo 认证')
        for key in BUILDS:
            self.add('build:' + key, '构建', key)
        self.add('build:zlg', '构建', 'ZLG CAN 桥构建')
        self.add('environment', '环境', 'ROS 与工作空间环境加载')
        self.add('can_ready', '硬件', 'CAN 设备初始化与 vcan/UP')
        self.add('gnss', '任务门控', 'GNSS 任务门控')
        for name, label in self.labels.items():
            self.add('process:' + name, '进程', label)
        self.add('cone_recorder', '记录', '锥桶信息记录')
        self.add('observer', '监控', '只读任务监控启动')
        for topic in TOPICS:
            self.add('topic:' + topic, '数据', topic)
        self.add('complete', '汇总', '全栈启动检查完成')
        sensor_only = 'sensor-only' in options
        build_only = 'build-only' in options
        if not build_only:
            self.skip('build:zlg', '正常启动由 ZLG 桥子脚本按需构建，设备初始化项验证最终结果')
        if sensor_only:
            for name in FULL_ONLY:
                self.skip('process:' + name, 'sensor-only 不启动此模块')
            for topic in ('定位输出', '任务状态广播'):
                self.skip('topic:' + topic, 'sensor-only 不检查此话题')
            self.skip('observer', 'sensor-only 不启动任务监控')
            self.skip('gnss', 'sensor-only 不启动任务机；传感器页仍显示GNSS状态')
        if 'manual-record' in options:
            self.skip('process:controller', '人工驾驶记录不启动控制器；CAN桥和接口均只收不发')
            self.skip('gnss', '人工驾驶记录无需发车门控；真实GNSS诊断继续记录')
        if 'brake-bench' in options:
            self.skip('cone_recorder', '台架模式不启动感知及锥桶记录')
            for name in set(PROCESS_NAMES) - {'zlg_can', 'controller', 'can_interface', 'mission_manager'}:
                self.skip('process:' + name, '制动台架不启动此模块')
            for topic in TOPICS:
                if topic != '任务状态广播':
                    self.skip('topic:' + topic, '制动台架不依赖传感器或定位输入')
            self.skip('gnss', '制动台架豁免GNSS，由任务机声明')
            self.skip('build:可视化构建', '制动台架不构建可视化')
            self.skip('build:华测构建', '仅使用惯导消息类型，不构建惯导驱动')
        if 'no-ins' in options:
            self.skip('process:chcnav', '--no-ins不启动或复用惯导；--with-ins恢复')
            self.skip('topic:华测惯导输出', '--no-ins不等待惯导数据')
            self.skip('topic:定位输出', '惯导已禁用，仅豁免定位首帧检查，不代表定位就绪')
            self.skip('build:华测构建', '--no-ins仅保留msg_interfaces消息包，不构建惯导驱动')
        elif 'reuse-ins' in options:
            self.skip('process:chcnav', '复用外部惯导；数据输出仍由原脚本检查')
        if not options.get('_rviz', 'no-rviz' not in options) and not build_only:
            self.skip('process:visualization', '--no-rviz 不启动可视化')
            self.skip('build:可视化构建', '--no-rviz 不构建可视化')
        if build_only:
            for key in self.rows:
                if not key.startswith('build:') and key != 'complete':
                    self.skip(key, '--build-only 不启动硬件和运行节点')

    def add(self, key, phase, label):
        self.rows[key] = {'phase': phase, 'label': label, 'status': '待启动验证',
                          'ok': None, 'detail': '原脚本执行到此项后才会验证；预检查通过不代表此项通过'}

    def set(self, key, status, detail, ok=None):
        if key in self.rows and self.rows[key]['status'] != '跳过':
            self.rows[key].update(status=status, detail=detail, ok=ok)

    def skip(self, key, reason):
        self.rows[key].update(status='跳过', detail=reason, ok=None)

    def refresh_cone_recorder(self, log_dir, active=False):
        if self.rows['cone_recorder']['status'] == '跳过' or not log_dir:
            return
        path = Path(log_dir) / 'perception/cones/summary.json'
        try:
            data = json.loads(path.read_text())
            if not isinstance(data.get('streams'), dict):
                raise ValueError('summary缺少streams')
            age = max(0., time.time() - data['updated_at'])
            finished = data['state'] == 'closed'
            dead = not finished and not matches(data['process'])
            labels = {'camera': '相机', 'camera_3d': '相机三维', 'lidar': '雷达', 'fused': '融合', 'map': '地图'}
            details, states = [], []
            now_ns = time.time_ns()
            for key, item in data['streams'].items():
                received, written = item['received'], item['written']
                receive_age = ((now_ns - int(item['last_receive_ns'])) / 1e9) if item['last_receive_ns'] else None
                if item['error'] or item['dropped'] or item['failed']:
                    status = '记录异常'
                elif finished:
                    status = '已结束'
                elif receive_age is None:
                    status = '等待数据'
                elif receive_age > 3:
                    status = '数据超时'
                elif not written:
                    status = '等待写入'
                elif item['last_count'] == 0:
                    status = '收到空帧'
                else:
                    status = '正在记录'
                states.append(status)
                details.append(f"{labels.get(key, key)} [{status}] {item['topic']}\n"
                               f"接收={received} 写入={written} 丢弃={item['dropped']} 失败={item['failed']} 空帧={item['empty']}\n"
                               f"末次接收(ns)={item['last_receive_ns']} 末次写入(ns)={item['last_write_ns']}\n"
                               f"文件={item['file']} 错误={item['error'] or '无'}")
            if data['state'] == 'error' or dead or age > 3 and not finished:
                state, ok = '记录异常', False
            elif '记录异常' in states:
                state, ok = '记录异常', False
            elif finished:
                state, ok = '已结束', True
            elif '数据超时' in states:
                state, ok = '数据超时', False
            elif '等待数据' in states or '等待写入' in states:
                state, ok = '等待数据', None
            else:
                state, ok = '正在记录', True
            message = f"目录：{path.parent}\n状态摘要年龄：{age:.1f}s\n错误：{data['error'] or ('记录进程已退出，未确认落盘完成' if dead else '无')}\n\n" + '\n\n'.join(details)
            self.set('cone_recorder', state, message, ok)
        except FileNotFoundError:
            self.set('cone_recorder', '记录异常' if self.cone_recorder_error else '等待启动' if active else '未启动',
                     self.cone_recorder_error or f'尚无记录状态：{path}；文件存在/预检查通过不代表正在记录',
                     False if self.cone_recorder_error else None)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.set('cone_recorder', '记录异常', f'读取记录状态失败：{path}\n{exc}', False)

    def consume(self, line):
        if line.startswith('[警告] 锥桶记录'):
            self.cone_recorder_error = line
        match = re.search(r'GNSS：(-?\d+)（.*?），门控=(.*)', line)
        if match:
            gate = match.group(2)
            ready = gate in ('通过', '不要求（车检）')
            self.set('gnss', 'GNSS门控通过' if gate == '通过' else gate, line, True if ready else None)
        if line.startswith('[启动] '):
            for name, label in self.labels.items():
                if line.startswith('[启动] ' + label + ' ...'):
                    self.set('process:' + name, '启动中', line)
        for name, label in self.labels.items():
            if line.startswith('[成功] ' + label + '：进程已启动'):
                self.set('process:' + name, '进程已启动', line, True)
            if line.startswith('[失败] ' + label):
                self.set('process:' + name, '失败', line, False)
        for label in TOPICS:
            key = 'topic:' + label
            if line.startswith('[检查] ' + label + '：等待 '):
                self.set(key, '等待数据', line)
            if line.startswith('[成功] ' + label + '：已收到 '):
                self.set(key, '已收到消息', line, True)
            if line.startswith('[失败] ' + label + '：'):
                self.set(key, '失败', line, False)
        for key, message in BUILDS.items():
            if line == '[成功] ' + message:
                self.set('build:' + key, '构建完成', line, True)
        if line.startswith('[成功] ROS 与硬件、算法工作空间环境加载完成'):
            self.set('environment', '环境已加载', line, True)
            for key in BUILDS:
                if self.rows['build:' + key]['ok'] is None:
                    self.set('build:' + key, '沿用安装产物', '原脚本加载安装环境；未执行本次构建', True)
        if line.startswith('[成功] CAN 盒已重新打开并初始化'):
            self.set('can_ready', '设备初始化通过', line, True)
        elif line.startswith('[成功] 已复用外部 CAN 桥'):
            self.set('can_ready', '外部桥接口通过', line, True)
            self.set('process:zlg_can', '复用外部进程', line, True)
        elif line.startswith('[重连]') or line.startswith('[启动] ' + self.labels['zlg_can']):
            self.set('can_ready', '初始化中', line)
        if line.startswith('[失败]') and any(word in line for word in ('CAN 桥', 'CAN 盒', '旧 CAN 桥', 'ZLG CAN 桥')):
            self.set('can_ready', '失败', line, False)
        if line.startswith('[成功] 只读任务监控已启动'):
            self.set('observer', '监控已启动', line, True)
        if line.startswith('[警告]') and '只读任务监控' in line:
            self.set('observer', '警告', line)
        if line.startswith('[成功] 全栈启动检查完成'):
            self.set('complete', '启动检查通过', line, True)
        if line.startswith('[成功] 华测、FSD、ZLG CAN 桥构建全部完成'):
            self.set('build:zlg', '构建完成', line, True)
            self.set('complete', '仅构建完成', line, True)

    def stopped(self, code):
        for key, item in self.rows.items():
            if key == 'process:zlg_can' and item['status'] == '复用外部进程':
                self.set(key, '外部桥未清理', item['detail'] + '\n本次运行结束，外部桥未由 FSD 停止；当前收报需独立确认')
            elif key.startswith('process:') and item['ok'] is True:
                self.set(key, '已停止', item['detail'] + '\n本次运行已停止；以上是启动时的验证记录')
            elif item['status'] in ('启动中', '等待数据', '初始化中'):
                self.set(key, '未完成', item['detail'] + f'\n原启动器结束，退出码={code}')
        if self.rows['complete']['ok'] is None and self.rows['complete']['status'] != '跳过':
            self.set('complete', '启动未完成', f'原启动器结束，退出码={code}；未完成全部启动检查', False if code else None)
