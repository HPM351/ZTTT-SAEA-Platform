"""按本地 PDF 来源名查找文献范围。出处为各文首页或封面后的题名与摘要。
条目只概述研究对象、方法及必要的适用性提醒。页数采用本地文件页序。
"""
from typing import NamedTuple


class Paper(NamedTuple):
    doi: str
    last_page: int
    kind: str
    scope: str


PAPERS = {
    "Andreev_相对论磁控管综述2019":
        Paper("10.1063/1.5100028", 20, "综述",
              "Andreev 等讨论相对论磁控管的截止、同步、模式和不同提取方案。不同装置的效率指标须回查原始论文与定义。"),
    "013105_1_5.0185541":
        Paper("10.1063/5.0185541", 8, "其他器件",
              "同轴超辐射相对论返波振荡器，涉及前置提取腔和内置模式转换器。"),
    "023102_1_5.0187084":
        Paper("10.1063/5.0187084", 10, "论文",
              "对称馈电级联相对论磁控管阵列的锁相条件涉及两套慢波结构之间的耦合。"),
    "035104_1_online":
        Paper("10.1063/1.5102151", 5, "理论与数值",
              "全腔提取方案同时改变台阶、提取角宽和端口位置，比较不能单独归因于缝角。"),
    "073107_1_online":
        Paper("10.1063/5.0089115", 8, "结构方案",
              "单台阶腔的 24 腔衍射输出磁控管用非规则环形超材料研究频率切换。"),
    "083102_1_5.0281707":
        Paper("10.1063/5.0281707", 11, "PIC 仿真",
              "X 波段 A8 衍射输出算例在部分磁场下出现准周期脉冲。瞬时峰值功率不能替代稳态效率。"),
    "095103_1_5.0230930":
        Paper("10.1063/5.0230930", 5, "数值研究",
              "衍射输出磁控管联合改变腔外半径和磁场进行调谐，不能当作半径的独立梯度。"),
    "104710_1_online":
        Paper("10.1063/5.0095784", 7, "数值与实验",
              "L 波段全腔提取磁控管比较给定电压、电流和磁场下的功率与效率，需区分实验与数值条件。"),
    "105133_1_5.0300130":
        Paper("10.1063/5.0300130", 8, "理论分析",
              "C 波段多天线提取模型考察天线位置、长度与输出功率，需保留天线布局与模式假设。"),
    "112109_1_online":
        Paper("10.1063/1.4967707", 11, "PIC 仿真",
              "12 台阶腔轴向提取磁控管采用 F 型透明阴极，讨论运行模式随条件改变的可能性。"),
    "113101_1_5.0232432":
        Paper("10.1063/5.0232432", 9, "理论与 PIC",
              "Ku 波段低磁场设计采用 24 腔，不能直接推出其他波段的最优腔数。"),
    "114706_1_5.0291698":
        Paper("10.1063/5.0291698", 7, "理论设计",
              "给定电压、磁场、频率和模式数后，以 Hull 和 Buneman–Hartree 条件约束半径反求。需检验解的存在与适用性。"),
    "2-27_Preliminary_Experimental_Research_on_Split-Cathode-Fed_Relativistic_Magnetron_With_Bidirectional_Emission_Structure":
        Paper("10.1109/TED.2023.3242854", 5, "仿真与实验",
              "S 波段分裂阴极、双向发射和 TEM 输出结构，考察空间电荷屏蔽与二极管电流。"),
    "A broadband and compact TE01 mode bend with hexagonal section for high-power microwave applications":
        Paper("10.1080/09205071.2024.2365285", 13, "传输部件",
              "六边形截面波导弯头中 TE01 与 TM11 等模式耦合，研究对象是传输段。"),
    "A_C-Band_Metamaterial_Relativistic_Magnetron_With_All-Cavity_Extraction":
        Paper("10.1109/TPS.2025.3631830", 7, "结构方案",
              "C 波段超材料磁控管在传输区全腔提取，讨论效率与阻抗的配合。"),
    "A_C-Band_Relativistic_Magnetron_With_a_Novel_Extraction_Structure":
        Paper("10.1109/TED.2023.3234017", 5, "数值研究",
              "C 波段磁控管新提取结构的模拟表现受电压、电流和磁场条件限制。"),
    "A_Compact_and_Lightweight_Relativistic_Magnetron_With_Permanent_Magnets":
        Paper("10.1109/LED.2025.3599640", 4, "结构方案",
              "S 波段永磁十腔旭日型设计通过环形连接改变交替叶片之间的耦合。"),
    "A_Compact_Dual-Band_Mode_Converter_for_High-Power_Microwave_Applications":
        Paper("10.1109/TMTT.2020.2997784", 11, "传输部件",
              "双频模式转换器的同轴和圆波导组合，转换效率与器件束波效率须分开。"),
    "A_Compact_L-Band_Relativistic_Magnetron_With_All-Cavity_Radial_Output":
        Paper("10.1109/TPS.2025.3568204", 4, "数值研究",
              "L 波段全腔径向输出设计利用耦合缝连接轴向扇形波导与径向矩形波导。"),
    "A_Compact_Relativistic_Magnetron_With_Diffraction_Output_of_TE_Mode":
        Paper("10.1109/TPS.2024.3369932", 6, "结构方案",
              "衍射输出系统借助同轴转换段获得 TE11 辐射，输出模式须与腔内方位模分开。"),
    "A_Cross-Band_High-Power_Microwave_Generator_With_Wide_Frequency_Tunability_Based_on_a_Relativistic_Magnetron_and_a_Radial_Transit-Time_Oscillator":
        Paper("10.1109/TED.2023.3336636", 6, "混合系统",
              "全腔轴向提取磁控管与径向渡越时间振荡器组合，调节后者得到的跨频带结果不能归入单管。"),
    "A_Cross-Band_Tunable_Relativistic_Magnetron_With_All_Cavity_Axial_Extraction":
        Paper("10.1109/TED.2023.3238387", 5, "结构方案",
              "全腔轴向提取结构在腔与提取波导间布置扇形金属调谐片，调谐依赖其具体位置和形状。"),
    "A_Flake_Graphite_Titanium_Dioxide_Composite_Cathode_for_S-Band_Relativistic_Magnetron":
        Paper("10.1109/TED.2024.3437342", 5, "阴极材料",
              "S 波段磁控管研究片状石墨与二氧化钛复合阴极，关注发射与脉冲缩短，不能据此推断半径斜率。"),
    "A_High-Efficiency_X-Band_Relativistic_Magnetron_With_External_Sector_Cavities_Operating_in_TE_Mode":
        Paper("10.1109/ACCESS.2025.3618748", 7, "结构方案",
              "X 波段外扇形腔 TE011 模与内腔 π 模耦合，外腔、内腔与输出波导模式须分别标注。"),
    "A_Lightweight_High-Power_Microwave_System_With_Tunable_Frequency_and_Polarization":
        Paper("10.1109/LMWT.2025.3647118", 4, "系统研究",
              "整机同时调节频率和极化，包含磁控管及配套部件，系统读数不能直接当作裸管指标。"),
    "A_Novel_A10_Relativistic_Diffraction_Output_High-Power_Magnetron_Operating_at_9.8_GHz":
        Paper("10.1109/TPS.2025.3615228", 5, "PIC 仿真",
              "X 波段 A10 衍射输出设计与先前 A8 结构作比较，腔数与工作频率同时有别。"),
    "A_Novel_Compact_High-Power_X-Band_Relativistic_Magnetron_With_Diffraction_Output":
        Paper("10.1109/TPS.2026.3675730", 6, "PIC 与实验",
              "紧凑 X 波段衍射输出磁控管缩短衍射输出天线，须区分天线尺度和互作用空间的变化。"),
    "A_Novel_Frequency-Tunable_Relativistic_Magnetron_With_Angular_Tuning":
        Paper("10.1109/LED.2026.3685598", 4, "结构方案",
              "扇形腔角度和外半径共同参与调谐，不能据此给出独立角度灵敏度。"),
    "A_Power_Enhanced_All-Cavity_Axial_Extraction_Relativistic_Magnetron_with_Self-Injected_Structure":
        Paper("10.1109/IVEC63678.2025.11115681", 2, "PIC 仿真",
              "固定电压下考察带自注入结构的全腔轴向提取磁控管，基准是文中的原结构。"),
    "All_Cavity-Magnetron_Axial_Extraction_Technique":
        Paper("10.1109/TPS.2012.2217758", 6, "PIC 仿真",
              "ICEPIC 比较特定磁控管的轴向 π 模提取方案。端口位置与所考察模式是比较条件。"),
    "An_Efficient_All_Cavity_Axial_Extraction_Relativistic_Magnetron_With_Virtual_Cathode":
        Paper("10.1109/TED.2020.2978888", 5, "结构方案",
              "L 波段全腔轴向提取中比较虚阴极与透明阴极驱动，须保留电子源和电流限制条件。"),
    "An_Efficient_Inverted_Relativistic_Magnetron_With_Virtual_Cathode":
        Paper("10.1109/TED.2021.3068688", 5, "PIC 仿真",
              "倒置磁控管采用外环形发射和虚阴极，阴阳极位置与常规圆柱模型有别。"),
    "An_Efficient_Low-Magnetic-Field-Operation_Superradiant_Relativistic_Backward-Wave_Oscillator_With_Front_Extraction_Structure":
        Paper("10.1109/TED.2023.3294895", 6, "其他器件",
              "超辐射返波振荡器的前置提取与低磁场工作。须区分脉冲峰值功率比和能量效率。"),
    "An_Improved_All-Cavity_Extraction_Relativistic_Magnetron":
        Paper("10.1109/LED.2025.3556564", 3, "仿真与实验",
              "改进型全腔提取结构用空心收集装置分散轴向泄漏电子沉积，涉及阳极等离子体条件。"),
    "Cascaded_Relativistic_Magnetron_With_Phase-Locked_Multiport_Extraction":
        Paper("10.1109/TED.2023.3294455", 6, "结构方案",
              "级联多端口锁相方案依赖双慢波结构与轴向耦合腔，不能凭单端口谱线判断锁相。"),
    "Compact_Dual-Frequency_Relativistic_Magnetron_With_TEM_Mode_Output":
        Paper("10.1109/TED.2020.3012424", 5, "结构方案",
              "双频 TEM 输出设计使用轴向分离的两个互作用区。该设计中的双频输出并不自动表示模式竞争。"),
    "Compact_Efficient_and_Frequency_Tunable_Relativistic_Magnetron_With_Reducing_Coaxial_Section_and_Tilted_Tuners":
        Paper("10.1109/TED.2023.3282194", 7, "结构方案",
              "缩径同轴段与倾斜调谐器配套，调频还需考虑输入阻抗和机械约束。"),
    "Compact_L_-Band_Relativistic_Magnetron_With_Diffraction_Output_of_TEM_Mode":
        Paper("10.1109/TED.2019.2945836", 6, "结构方案",
              "L 波段 TEM 衍射输出方案用脊圆波导减小径向尺寸，须区分提取段与谐振腔。"),
    "Compact_Relativistic_Magnetron_With_Omnidirectional_Radiation_Through_a_Slotted_Waveguide_Array_Antenna":
        Paper("10.1109/TED.2021.3059385", 6, "系统研究",
              "全向辐射由衍射输出与开缝波导阵列天线组合实现，辐射方向图不能判定腔内模式。"),
    "Design_and_Simulation_of_a_Relativistic_S-Band_Inverted_Magnetron":
        Paper("10.1109/IVEC45766.2020.9520558", 2, "PIC 仿真",
              "从既有设计缩放并重新设计 S 波段倒置磁控管，需采用倒置结构对应的模型。"),
    "Design_of_a_Broad_Bandwidth_TM_01_Mode_Waveguide_Bend_for_High-Power_Microwave_Applications":
        Paper("10.1109/TMTT.2023.3264579", 8, "传输部件",
              "椭圆截面 TM01 弯头的模式耦合与传输带宽，不能用作振荡器调谐带宽。"),
    "Design_of_a_Coupling_Structure_For_Peer-to-Peer_Phase-Locked_All-Cavity-Extraction_Multiport_Relativistic_Magnetron":
        Paper("10.1109/IVEC56627.2023.10157952", 2, "耦合部件",
              "多端口互锁相设计考察同轴 TEM 到径向矩形波导 TE10 的转换，转换指标不能单独证明锁相。"),
    "Direct_Generation_of_Switchable_Circularly_Polarized_High-Power_Microwaves_via_Virtual_Cathode_Diocotron_Instability_in_a_Relativistic_Magnetron":
        Paper("10.1109/TMTT.2026.3653646", 9, "实验研究",
              "虚阴极结构中研究 diocotron 不稳定性与可切换圆极化，须有极化和电子动力学诊断。"),
    "Efficient_Relativistic_Magnetron_With_a_Split_Cathode":
        Paper("10.1109/TED.2021.3067625", 5, "结构方案",
              "分裂阴极的两侧锥形发射体通过轴向电子流形成虚阴极，需保留该发射机制。"),
    "Experimental_Investigation_of_a_Relativistic_Magnetron_With_Reducing_Coaxial_Section_and_Tilted_Tuners":
        Paper("10.1109/TED.2026.3654498", 6, "实验研究",
              "缩径同轴段和倾斜调谐器方案比较四种阴极，分别报告平均功率与峰值功率。"),
    "Experimental_investigation_of_an_l_band_all_cavity_axial_extraction_relativistic_magnetron":
        Paper("10.1109/PPC.2017.8291163", 4, "实验研究",
              "L 波段六腔轴向全腔提取实验将相邻腔耦合至轴向输出结构，结论限于该耦合方式。"),
    "Experimental_Research_on_an_X-Band_Magnetron_Fed_by_Solid_and_Split_Cathodes":
        Paper("10.1109/TPS.2024.3450928", 11, "实验研究",
              "X 波段衍射输出磁控管比较实心与分裂阴极驱动，需核对脉冲条件。"),
    "Experimental_Studies_on_the_A6_Relativistic_Magnetron_With_Permanent_Magnet":
        Paper("10.1109/TPS.2011.2160097", 5, "实验研究",
              "A6 永磁磁控管实验考察具体磁体配置。轴向场最大值不能代替互作用区均匀场。"),
    "Final_version-Numerical_Studies_on_Superradiant_Relativistic_Backward-wave_Oscillator_with_Coupling_Output_of_textTE_11_Mode":
        Paper("10.1109/IVEC56627.2023.10157747", 2, "其他器件",
              "超辐射返波振荡器的谐振反射与耦合输出数值研究，峰值功率比不能充当能量效率。"),
    "Frequency_Agility_in_the_24-Cavity_Relativistic_Magnetron_With_Diffraction_Output_Using_Rectangular_Void_Ring_Metamaterial":
        Paper("10.1109/TPS.2023.3279430", 6, "PIC 仿真",
              "24 腔衍射输出结构借助矩形空隙超材料环调频，与其他腔数比较时设计也改变。"),
    "High-Efficiency_Compact_5.8-GHz_Magnetron_With_Novel_Vane_Design_by_Electromagnetic_Field_Analysis":
        Paper("10.1109/TPS.2025.3621277", 8, "连续波器件",
              "5.8 GHz 连续波磁控管的叶片形状与电磁场设计，不能把效率直接移作脉冲相对论磁控管基准。"),
    "Investigation_on_Multi-Port_Radial_Extraction_S-Band_Relativistic_Magnetron":
        Paper("10.1109/IVECIVESC60838.2024.10695001", 2, "CST 研究",
              "A6 多端口径向提取对比提取腔位置和数量，涉及模式隔离和有载品质因数。"),
    "Multiport_Relativistic_Magnetron_for_Phased_Array_Application":
        Paper("10.1109/TED.2022.3144122", 6, "系统研究",
              "相控阵使用的 S 波段多端口磁控管重视端口间相位差和稳定性，须有相位数据。"),
    "Numerical_Studies_on_an_Efficient_Coaxial_Superradiant_Relativistic_Backward_Wave_Oscillator_With_Low_Magnetic_Field":
        Paper("10.1109/TPS.2023.3314740", 7, "其他器件",
              "低磁场同轴超辐射相对论返波振荡器的慢波结构和输出模式数值研究。"),
    "Operation_Characteristics_of_A6_Relativistic_Magnetron_Using_Single-Stepped_Cavities_With_Axial_Extraction":
        Paper("10.1109/TPS.2014.2352353", 5, "PIC 仿真",
              "A6 单台阶腔轴向提取考察施加电压与电子效率，需与整机和端口效率分开。"),
    "Particle-in-Cell_Simulations_of_Relativistic_Magnetron_With_Axial_Symmetrical_Split_Output":
        Paper("10.1109/TPS.2023.3276922", 5, "PIC 仿真",
              "轴向对称分路输出研究外部品质因数与谐振腔场分布，不能把外部品质因数当作有载值。"),
    "Preliminary_Experimental_Study_on_a_Compact_Relativistic_Magnetron_With_Diffraction_Output_of_TEM_Mode":
        Paper("10.1109/TED.2022.3225139", 5, "实验研究",
              "紧凑型 TEM 衍射输出磁控管的加速器实验用于检验低阶输出模式，需另核腔内模式。"),
    "Relativistic_magnetron_with_diffraction_output_MDO_with_a_permanent_magnet_anode_block_configuration":
        Paper("10.1109/IVEC.2018.8391646", 2, "结构方案",
              "透明阴极衍射输出磁控管讨论永磁阳极组件作为轴向磁场来源。"),
    "Research_on_Typical_Displacement_Current_Peak_in_Relativistic_Magnetron_Priming":
        Paper("10.1109/TED.2022.3198392", 6, "理论分析",
              "起振阶段电压突变引起的位移电流峰用作诊断线索，不代表稳态发射电流。"),
    "Rising-Sun_Relativistic_Magnetron_with_Secondary_Electron_Material_Axially_Locally_Composite_Cathode":
        Paper("10.1109/IVEC56627.2023.10156965", 2, "PIC 仿真",
              "旭日型结构比较轴向局部复合阴极二次电子材料方案，依赖材料和发射模型。"),
    "S-Band_GW-Level_Relativistic_Magnetron_Operating_at_Relatively_Low_Applied_Voltage":
        Paper("10.1109/TMTT.2021.3128649", 8, "实验研究",
              "S 波段八腔矩形叶片与台阶衍射输出组合，较低电压表现限于原装置和场条件。"),
    "S_-Band_Relativistic_Magnetron_Operation_With_Multichannel_Radial_Outputs_of_the_Microwave_Power":
        Paper("10.1109/TPS.2016.2647320", 6, "实验研究",
              "六叶片 S 波段磁控管采用多通道径向提取，总输出与单端口功率须分开。"),
    "Study_on_a_C-Band_Relativistic_Magnetron_With_an_Improved_Extraction_Structure":
        Paper("10.1109/TED.2025.3617476", 7, "仿真与实验",
              "C 波段改进提取方案中，准方波与非理想电压波形的仿真效率有别。两种仿真都须与实测分开。"),
    "The_Characteristics_Research_on_A6_Relativistic_Magnetron_With_Diffraction_Output_Operating_in_the_Negative_First_Harmonic_of_2pi__3_Mode":
        Paper("10.1109/TPS.2019.2927358", 7, "理论与 PIC",
              "A6 衍射输出研究 2π/3 模的负一次空间谐波，不能套用 π 模基波的同步参数。"),
    "X-Band_Relativistic_Magnetron_with_TE11_Mode_Diffraction_Output_Simulation":
        Paper("10.1109/PPPS56198.2025.11248468", 2, "仿真研究",
              "X 波段 TE11 衍射输出设计，输出波导模式不能直接确定腔内方位模。"),
}
