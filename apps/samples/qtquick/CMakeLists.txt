cmake_minimum_required(VERSION 3.21)
project(bigos_sample_qtquick VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)

find_package(Qt6 6.4 REQUIRED COMPONENTS Quick Gui Qml)
qt_standard_project_setup()

qt_add_executable(bigos-sample-qtquick main.cpp)
qt_add_qml_module(bigos-sample-qtquick
    URI BigosSample
    VERSION 1.0
    RESOURCE_PREFIX /qt/qml
    QML_FILES Main.qml
)
target_link_libraries(bigos-sample-qtquick PRIVATE Qt6::Quick Qt6::Gui Qt6::Qml)

install(TARGETS bigos-sample-qtquick RUNTIME DESTINATION bin)
