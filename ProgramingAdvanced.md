# 机器人足球-视觉组文档

<!-- 在这里可以添加一些徽章，例如构建状态、许可证等 -->
[![LICENSE](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

> 还没想好放啥

## ✨ 介绍

这里存放了策略进阶的内容。

在观看本文档前，你必须要了解：

- 📜 [**组委会提供的规则**](/rules/2025_Brazil_rules.pdf)

- 💻 如何使用一台电脑

- 🔍 如何使用搜索引擎

- 🧠 一颗完整的大脑

- ❓ [《如何智慧的提问》](https://manual.njust.wiki/notes/freshGuide/smart-questions/)

- [`Python`基本语法](https://www.runoob.com/python3/python3-basic-syntax.html)

- [`Python`如何导入库](https://www.runoob.com/python3/python3-module.html)

- [`Python`条件控制](https://www.runoob.com/python3/python3-conditional-statements.html)

- [`Python`循环语句](https://www.runoob.com/python3/python3-loop.html)

## 基础规则

机器人的方向描述统一以从提手处往下观察，航向角`0˚`为正方向，逆时针为正，即`90˚`为左侧，`270˚`为右侧

> 实际上是为了遵循`ROS`的规则，为后续封装节点做准备。

### 方向和坐标系统

方向和坐标系统分绝对和相对

<image src="../RoboCupJuniorModels/.readme/images/field.png" width=30%/>

| 名称   |   场地坐标系   |   机体坐标系   |
| :----: | :----: | :----: |
| 参考点 | 以球场中圈圆心为原点 | 以机器人中心为原点 |
| 参考方向 | 对方球门中心为正方向 | 指南针0˚为正方向 |


## 基础命名规范
### 所有函数命名必须遵行大驼峰 用英文命名 例如 `ChassisAngle`,`ChasingBall`, etc.
### 所有变量命名必须遵行蛇峰 用英文命名 例如 `my_robot`,`my_position`, etc.
命名前缀

| 名称   |   含义   |
| :----: | :----: |
| field | 针对场地坐标系 |
| robot | 针对机体坐标系 |
| direct | 原始数据 |
| _ | class内的变量，不推荐直接读取 |


 其他目前自己内部定义的名词
| 名称   |   含义   |
| :----: | :----: |
| Self | 机器人自己 |
| Peer | 队友 |
| Ball | 球 |
| Chassis | 所有机器人底盘(包括队友) |
| Enemy | 敌方机器人底盘 |

## 基础语法

为了方便`上层策略开发`和`解决现场题`，我们逐渐形成了多种多样的`模块`，现在集中封装在`/src/LunaPre.py`下，模块名称就是`LunaPre`

```python
from LunaPre import *
```

推荐使用这句话[**导入模块**](https://www.runoob.com/python3/python3-module.html),这样可以方便后续编写。

### 机体坐标系统

> 还在为现场题目的各种走点而苦恼吗？还在为了距离传感器由于场地不同而苦恼如何重新测量吗？还在选择用 _卷尺_ 测量场地力的点吗？大人，时代变了！我们的**集成坐标系统**可以让你一行代码完成对**场地里任意一个点**的移动。

```python
UnitedPosition = Positions()
```

`UnitedPosition`对象就是接下来你需要用到的一切，其中包含了很多实用的`Method 方法`或者说`功能函数`。

### `Robot_Ball_Pos` 获取球在 _机体坐标_ 下的位置：
```python
    def Robot_Ball_Pos(self):
        return self.vision_data["ball_pos"]
```
顾名思义，获取`球`在机体坐标系下的位置，输出示例:
```python
print(UnitedPosition.Robot_Ball_Pos())
>>>[7.2,0.0]
```
在这个例子中，我们打印他的输出结果，是一个由两个浮点数组成的列表，其中第0项是**X**的坐标，第1项是**Y**的坐标。这个情况就是球在机器正前方**7.2cm**的位置。

### `Robot_Chassis_Pos` 获取底盘在 _机体坐标_ 下的位置
```python
    def Robot_Chassis_Pos(self):
        return self.vision_data["chassis_pos"]
```
顾名思义，获取`所有底盘`在机体坐标系下的位置，输出示例:
```python
print(UnitedPosition.Robot_Chassis_Pos())
>>>[[9.2,0.0,20,20,0.85378],[15.3,0.0,20,20,0.85378]]
```
在这个例子中，我们打印他的输出结果，是由多个列表组成的列表，子列表是由5个浮点数组成的，其中第0项是**X**的坐标，第1项是**Y**的坐标。这个情况就是底盘在机器正前方**9.2cm**的位置。其他的内容一般不做了解。

### 场地坐标系统

### `Field_Robot_Pos` 获取球在 _场地坐标_ 下的位置：
```python
    def Field_Robot_Pos(self,lower:bool|None = False):
        _distance = self.direct_distance()
        if _distance == [0xfff,0xfff,0xfff,0xfff]:
            chassis.stop()
            return [0xfff,0xfff,0xfff]
        if (_distance[0]+_distance[2]) < (cfg.Bounds.Long)*self.LidarScale*self.BoundsScale:
            if _distance[0] > _distance[2]:
                Y = cfg.Bounds.Long*self.LidarScale/2 - _distance[0]
            else:
                Y = _distance[2] - cfg.Bounds.Long*self.LidarScale/2
        else:
            Y = ((cfg.Bounds.Long*self.LidarScale/2 - _distance[0]) + (_distance[2] - cfg.Bounds.Long*self.LidarScale/2))/2
        if _distance[1]+_distance[3] < (cfg.Bounds.Short - 50)*self.LidarScale*self.BoundsScale:
            if _distance[1] > _distance[3]:
                X = -(cfg.Bounds.Short*self.LidarScale/2 - _distance[1])
            else:
                X = -(_distance[3] - cfg.Bounds.Short*self.LidarScale/2)
        else:
            X = -((cfg.Bounds.Short*self.LidarScale/2 - _distance[1]) + (_distance[3] - cfg.Bounds.Short*self.LidarScale/2))/2
        self.LidarPos = [Y/10,X/10,compass()]
        logger.info("[Absolute] Robot Position: %s"%self.LidarPos)
        return self.LidarPos
```
顾名思义，获取`自己`在场地坐标系下的位置，输出示例:
```python
print(UnitedPosition.Field_Robot_Pos())
>>>[90.3,0.0，1.324542]
```
在这个例子中，我们打印他的输出结果，是1个由3个浮点数组成的列表，其中第0项是**X**的坐标，第1项是**Y**的坐标,第2项是**航向角**。这个情况就是机器在对方球门前(即X坐标90.3cm，Y坐标0cm)，面朝着1°的位置的时候的数据。

### `Field_Chassis_Pos` 获取球在 _场地坐标_ 下的位置：
```python
    def Field_Chassis_Pos(self):
        ChassisRawList = self._Get_Chassis_Pos()
        SelfX,SelfY,SelfZ = self.Field_Robot_Pos()
        OutputDistanceList = []
        for c in ChassisRawList:
            cDistance = math.sqrt(c[0]**2 + c[1]**2)
            if c[1] == 0:
                ChassisRltAngle = 0
            try:
                ChassisRltAngle =  -int(math.degrees(math.atan2(c[0],c[1])) - 90)
            except ZeroDivisionError:
                ChassisRltAngle =  0
            ChassisAngleAngle = ChassisRltAngle + SelfZ
            if ChassisAngleAngle > 360:
                ChassisAbsAngle = ChassisAngleAngle - 360
            else:
                ChassisAbsAngle = ChassisAngleAngle
            AbsChassisCache = [
                cDistance * math.sin(math.radians(ChassisAbsAngle)) + SelfY,
                cDistance * math.cos(math.radians(ChassisAbsAngle)) + SelfX,
                c[2],
                c[3]
                ]
            OutputDistanceList.append(AbsChassisCache)
        return OutputDistanceList
```
顾名思义，获取`所有底盘(不包含自己)`在场地坐标系下的位置，输出示例:
```python
print(UnitedPosition.Field_Chassis_Pos())
>>>[[9.2,0.0],[15.3,0.0]]
```
在这个例子中，我们打印他的输出结果，是由多个列表组成的列表，子列表是由2个浮点数组成的，其中第0项是**X**的坐标，第1项是**Y**的坐标。这个情况就是底盘在场地坐标，X坐标**9.2cm**、Y坐标**0.0cm**的位置。


## 其他碎碎念
### 通讯
通讯有蓝牙，wifi两种方式 都不稳定，后续会开发uart通讯
通讯函数需要包含`MessageCahce`,`Send`两个核心功能

## ReasonData
### 日志 logger
日志等级分: `info`,`debug`,`warning`,`success`,`error`五个等级
<table>
    <tr>
        <td>info</td>
        <td>记录普通信息 例如球的坐标 自己的坐标等基础数据</td>
    </tr>
    <tr>
        <td>debug</td>
        <td>记录只会在调试阶段用到的变量 例如电机编码器数值</td>
    </tr>
    <tr>
        <td>warning</td>
        <td>记录不符合预期 但是不值得阻塞主程序继续进行的异常情况</td>
    </tr>
    <tr>
        <td>error</td>
        <td>记录不符合预期 必须要阻塞程序/报错之前的所有变量</td>
    </tr>

</table>

### 配置文件
配置文件是json文件，用于存储例如机器人的编号，加载的下位机系统，端口号等每台机器可能不同变量信息
> 具体内容看注释 不再赘述

### 数据库
支援未来